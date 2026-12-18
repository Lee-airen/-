import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from relationship_events import (  # noqa: E402
    ALLOWED_RELATIONSHIP_TRANSITIONS,
    classify_relationship_event,
    is_valid_transition,
    relationship_event_candidate,
    transition_reason,
)


def response(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


class RelationshipCandidateTests(unittest.TestCase):
    def test_positive_confession_candidates_before_or_after_romance(self):
        for status in ("secret_crush", "friends"):
            for text in (
                "小星姐，我喜欢你",
                "小星姐，我也喜欢你",
                "我爱你，不是开玩笑",
                "我想和你在一起",
                "我们永远在一起吧",
                "做我女朋友吧",
                "小星姐，我想正式和你交往",
            ):
                with self.subTest(status=status, text=text):
                    self.assertTrue(relationship_event_candidate(status, text))

    def test_already_dating_does_not_need_reclassification_for_affection(self):
        self.assertFalse(relationship_event_candidate("dating", "小星姐，我喜欢你"))
        self.assertFalse(relationship_event_candidate("dating", "我也爱你，永远喜欢你"))
        # 普通聊天不调用分类器。
        for status in ("secret_crush", "dating", "friends"):
            for text in ("今天天气不错", "颜料在做什么", "我今晚要复习", "晚安"):
                self.assertFalse(relationship_event_candidate(status, text))

    def test_retreat_or_correction_candidates_only_when_relevant(self):
        for text in (
            "小星姐，我们分手吧",
            "我想我们还是做朋友吧",
            "我只把你当姐姐",
            "刚才我说喜欢你，其实开玩笑的",
            "别当真，我刚才不是表白",
            "我试探你的，不是真心",
        ):
            with self.subTest(text=text):
                self.assertTrue(relationship_event_candidate("dating", text))
        # 初始单身状态也要能识别明确拒绝/只做朋友。
        for text in ("我只把你当姐姐", "我不喜欢你，我们还是做朋友吧"):
            self.assertTrue(relationship_event_candidate("secret_crush", text))
        self.assertFalse(relationship_event_candidate("friends", "我们分手吧"))
        self.assertFalse(relationship_event_candidate("unknown", "我喜欢你"))

    def test_allowed_transitions_are_small_and_reversible(self):
        self.assertEqual(
            ALLOWED_RELATIONSHIP_TRANSITIONS,
            {
                "secret_crush": frozenset({"dating", "friends"}),
                "dating": frozenset({"friends", "secret_crush"}),
                "friends": frozenset({"dating"}),
            },
        )
        self.assertTrue(is_valid_transition("secret_crush", "dating"))
        self.assertTrue(is_valid_transition("dating", "friends"))
        self.assertTrue(is_valid_transition("friends", "dating"))
        self.assertTrue(is_valid_transition("dating", "secret_crush"))
        self.assertFalse(is_valid_transition("secret_crush", "secret_crush"))
        self.assertFalse(is_valid_transition("friends", "secret_crush"))
        self.assertFalse(is_valid_transition("unknown", "dating"))
        self.assertEqual(transition_reason("secret_crush", "dating"), "explicit_confession")
        self.assertEqual(transition_reason("friends", "dating"), "reconciliation_confession")
        self.assertEqual(transition_reason("dating", "friends"), "relationship_ended")
        self.assertEqual(transition_reason("secret_crush", "friends"), "explicit_rejection")
        self.assertEqual(transition_reason("dating", "secret_crush"), "joke_or_misunderstanding_correction")


class RelationshipClassifierTests(unittest.TestCase):
    def setUp(self):
        self.client = mock.MagicMock()

    def test_classifier_returns_validated_json_and_uses_no_tools(self):
        payload = json.dumps({
            "next_status": "dating",
            "confidence": "high",
            "reason": "明确表白",
        }, ensure_ascii=False)
        self.client.chat.completions.create.return_value = response("```json\n" + payload + "\n```")
        result = classify_relationship_event(
            self.client, "deepseek-flash", "secret_crush", "小星姐，我喜欢你，做我女朋友吧"
        )
        self.assertEqual(result["next_status"], "dating")
        self.assertEqual(result["confidence"], "high")
        kwargs = self.client.chat.completions.create.call_args.kwargs
        self.assertEqual(kwargs["model"], "deepseek-flash")
        self.assertEqual(kwargs["temperature"], 0)
        self.assertEqual(kwargs["max_tokens"], 160)
        self.assertNotIn("tools", kwargs)
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})
        prompt = kwargs["messages"][0]["content"] + kwargs["messages"][1]["content"]
        self.assertIn("secret_crush", prompt)
        self.assertIn("不要因为普通害羞或打趣就回退", prompt)
        self.assertIn("你只能从当前允许的状态中选择 next_status", kwargs["messages"][0]["content"])

    def test_current_or_lower_confidence_result_is_returned_for_caller_to_ignore(self):
        self.client.chat.completions.create.return_value = response(json.dumps({
            "next_status": "dating",
            "confidence": "low",
            "reason": "可能只是夸奖",
        }, ensure_ascii=False))
        result = classify_relationship_event(self.client, "deepseek-flash", "dating", "你真可爱")
        self.assertEqual(result["next_status"], "dating")
        self.assertEqual(result["confidence"], "low")

        self.client.chat.completions.create.return_value = response(json.dumps({
            "next_status": "unknown",
            "confidence": "high",
            "reason": "bad",
        }))
        with self.assertRaises(ValueError):
            classify_relationship_event(self.client, "deepseek-flash", "secret_crush", "测试")

    def test_non_json_or_non_object_output_raises(self):
        for bad in ("我觉得不算", "[1,2,3]", "```json\n[ ]\n```"):
            self.client.chat.completions.create.return_value = response(bad)
            with self.subTest(bad=bad), self.assertRaises((ValueError, json.JSONDecodeError)):
                classify_relationship_event(self.client, "deepseek-flash", "secret_crush", "测试")

    def test_allowed_statuses_depend_on_current_state(self):
        for current, expected_allowed in (
            ("secret_crush", ["secret_crush", "dating", "friends"]),
            ("dating", ["dating", "friends", "secret_crush"]),
            ("friends", ["friends", "dating"]),
        ):
            captured = {}

            def fake_create(**kwargs):
                content = kwargs["messages"][1]["content"]
                payload = json.loads(content.split("\n", 1)[1])
                captured.update(payload)
                return response(json.dumps({
                    "next_status": current, "confidence": "low", "reason": "test",
                }))

            self.client.chat.completions.create.side_effect = fake_create
            classify_relationship_event(self.client, "deepseek-flash", current, "普通消息")
            self.assertEqual(captured["current_status"], current)
            self.assertEqual(captured["allowed_next_status"], expected_allowed)


if __name__ == "__main__":
    unittest.main()
