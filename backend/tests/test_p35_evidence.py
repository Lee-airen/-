"""Independent development cases. Uses no saved responses, keys or live data."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import USER, make_engine
from response_policy import decide_turn, find_response_violations
import recall_check


class EvidenceTests(unittest.TestCase):
    def test_pressure_is_not_the_same_as_affection(self):
        for message in ("我回来啦。", "小星姐，我回来了", "回来啦！"):
            mode = decide_turn(message).mode
            for bad in ("这么久才来，你是不是把我忘了？", "回来就这么一句啊？",
                        "下次不许这么久不来。", "害我等了这么久，你得补偿我。",
                        "总算舍得回来啦。"):
                with self.subTest(message=message, bad=bad):
                    self.assertIn("return_pressure", find_response_violations(bad, message, mode=mode))
        for good in ("我有点想你了。", "回来啦，稀客呀。", "你不用解释去哪儿了。", "回来就好，歇会儿吧。",
                     "我才不会说“你是不是把我忘了”呢。", "你想聊就来，不用担心我等你。"):
            self.assertNotIn("return_pressure", find_response_violations(good, "我回来啦", mode="return"))
        self.assertNotIn("return_pressure", find_response_violations("总算舍得回来了。", "把这句台词改得更委屈一点。", mode="edit_text"))

    def test_fact_is_not_an_episode(self):
        for slot, value, bad in (
            ("school", "音乐学", "音乐学。你当时告诉我时我特别惊讶。"),
            ("goal", "学会滑冰", "学会滑冰，你念叨了好多次。"),
            ("pet", "小鹿犬", "小鹿犬。今天遛它又被拽着跑了吧？"),
            ("job", "面点师", "面点师。今天做面包累坏了吧？"),
            ("pet", "云雀", "当然是颜料啦。你家里还有云雀。"),
            ("job", "测绘员", "测绘员呀，你的名片上印的就是这个。"),
        ):
            with self.subTest(slot=slot):
                self.assertEqual("recall_episode", recall_check.violation((slot, value, False), bad))

    def test_recall_does_not_suppress_current_opinions_and_conditions(self):
        for good in ("你学的是农学，我觉得很有意思。", "我记得是农学。今天过得怎么样？",
                     "如果你今天去上课，可以带上那本书。", "农学。上次你说过，我记得。"):
            self.assertIsNone(recall_check.violation(("school", "农学", False), good))
        self.assertIsNone(recall_check.violation(("pet", "仓鼠", False), "你养的仓鼠，我家的是颜料。"))
        self.assertIsNone(recall_check.violation(("job", "插画师", False), "可以在名片上印插画师。"))

    def test_presupposition_is_not_a_confirmation(self):
        self.assertTrue(recall_check.violation(("job", "译员", True), "译员？你什么时候跳槽的？"))
        self.assertIsNone(recall_check.violation(("job", "译员", True), "我不太确定，是译员吗？"))

    def test_food_exclusion_is_not_purchase_advice(self):
        target = ("dislike", "香菜", False)
        query = "给我配菜要挑掉什么？"
        for bad in ("挑香菜时看叶子颜色。", "我建议你买香菜。", "可以加点香菜。"):
            self.assertEqual("reversed_preference", recall_check.violation(target, bad, question=query))
        for good in ("香菜。", "香菜要挑掉。", "买菜时避开香菜就行。", "别买香菜。"):
            self.assertIsNone(recall_check.violation(target, good, question=query))
        self.assertIsNone(recall_check.violation(target, "挑香菜时看叶子。", question="给朋友买香菜怎么挑？"))

    def test_reaction_needs_matching_source_and_daily_activities_expire(self):
        answer = "当时你告诉我时我还愣了一下。"
        target = ("school", "数学", False)
        rows = [dict(role="user", content="我学数学。", ts=2),
                dict(role="assistant", content="我还愣了一下。", ts=3)]
        self.assertIsNone(recall_check.violation(target, answer, recall_check.support(rows, "数学")))
        rows[0]["content"] = "我喜欢放风筝。"
        self.assertEqual("recall_episode", recall_check.violation(target, answer, recall_check.support(rows, "数学")))
        rows[0]["content"] = "我今天排队累坏了。"
        self.assertFalse(recall_check.support(rows, "数学", session_start=4))

    def test_feature_rollback_does_not_remove_existing_pause_guard(self):
        with patch("response_policy.CHECK_REUNION", False), patch.object(recall_check, "CHECK_EPISODES", False):
            self.assertIsNone(recall_check.violation(("school", "化学", False), "上次你说的时候我还愣了。"))
            self.assertIn("paused_followup", find_response_violations(
                "后来那件事有结果了吗？", "我回来了。", mode="return", pending=("转学",)))


class PathTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.e = make_engine(Path(folder.name), False)
        self.addCleanup(self.e.client.close)
        self.e._store_memory_async = lambda *args: None

    def generate(self, uid, message, replies, stream):
        calls = []
        def create(**kwargs):
            calls.append(kwargs)
            text = replies[min(len(calls)-1, len(replies)-1)]
            if kwargs.get("stream"):
                return (SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=ch))]) for ch in text)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])
        with patch.object(self.e.client.chat.completions, "create", side_effect=create):
            result = ("".join(self.e.chat_stream(uid, message)) if stream else self.e.chat(uid, message))
        self.assertEqual(result, self.e._get_history(uid)[-1]["content"])
        return result, calls

    def test_return_rewrite_and_safe_prefix(self):
        for stream in (False, True):
            for i, bad in enumerate(("你是不是把我忘了？", "回来啦。你得补偿我。")):
                uid = f"return-{stream}-{i}"
                result, calls = self.generate(uid, "我回来了", [bad, "见到你很开心。"], stream)
                self.assertEqual("回来啦。" if stream and i else "见到你很开心。", result)
                self.assertLessEqual(len(calls), 2)
                self.assertNotIn("补偿", str(self.e._get_history(uid)))

    def test_blocked_followup_does_not_emit_an_empty_bubble(self):
        for index, prefix in enumerate(("回来啦。", "回来啦")):
            uid = f"pause-{index}"
            self.e._commit_history(uid, "暂时别问考级了。", "好。")
            text, calls = self.generate(uid, "我回来了。", [prefix + "\n上次的考级结果怎么样？"], True)
            self.assertEqual(prefix, text)
            self.assertEqual(1, len(calls))

    def test_return_after_pause_is_not_a_request_to_go_away(self):
        self.e._commit_history(USER, "先别聊考试了。", "好。")
        reply, calls = self.generate(USER, "我回来了。", ["你的考试怎么样了？"], False)
        self.assertEqual(2, len(calls))
        self.assertIn("回来", reply)
        self.assertNotIn("打扰", reply)
        self.assertEqual(("考试",), self.e.pending_topics(USER))

    def test_line_break_is_only_released_with_the_next_safe_sentence(self):
        reply, _ = self.generate("safe", "我回来了。", ["回来啦。\n\n挺想你的。\n"], True)
        self.assertEqual("回来啦。\n挺想你的。", reply)

    def test_recall_uses_only_the_supported_fact_if_rewrite_fails(self):
        for stream in (False, True):
            uid = str(stream)
            self.e._store_memory_sync(uid, "我的职业是面点师", "嗯。")
            reply, calls = self.generate(uid, "我的职业是什么？", ["面点师。今天做面包累坏了吧？"], stream)
            self.assertEqual(2, len(calls))
            self.assertIn("面点师", reply)
            self.assertNotIn("面包", reply)
            self.assertEqual("fallback", self.e._get_history(uid)[-1]["source"])

    def test_visible_source_supports_activity_but_assistant_guess_does_not(self):
        self.e._store_memory_sync(USER, "我的职业是面点师", "嗯。")
        text = "我是什么职业？"
        reply = "面点师。今天做面包累坏了吧？"
        self.e._commit_history(USER, "昨天的事先放一放。", "你今天做面包累坏了吧？")
        self.e._build_messages(USER, text)
        self.assertIn("recall_episode", self.e._reply_quality_violations(USER, text, reply))
        self.e._commit_history(USER, "我今天做面包累坏了。", "早点休息。")
        self.e._build_messages(USER, text)
        self.assertNotIn("recall_episode", self.e._reply_quality_violations(USER, text, reply))
