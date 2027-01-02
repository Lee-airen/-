"""P3-3 development contrasts. These cases are not a sealed evaluation."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import response_policy as policy
import tone_samples
from acceptance.p1_continuity import Clock, USER, isolated_clock, make_engine


class DialogueTests(unittest.TestCase):
    def test_daytime_farewell_uses_snapshot_time_without_overruling_sleep(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as folder, isolated_clock(clock), \
                patch.object(tone_samples, "FLEXIBLE_FAREWELL", True):
            e = make_engine(Path(folder), False)
            self.addCleanup(e.client.close)
            clock.at = clock.at.replace(hour=15)
            snap = e._prepare_turn(USER, "我要去写作业了，今天先不聊了。")
            clock.at = clock.at.replace(hour=22)
            daytime, _ = e._assemble_messages(snap)
            self.assertIn("现在是白天", daytime[-2]["content"])
            self.assertNotIn("现在是白天", str(e._build_messages(USER, "我要去写作业了")))
            clock.at = clock.at.replace(hour=15)
            self.assertNotIn("现在是白天", str(e._build_messages(USER, "我准备睡觉了")))
            self.assertFalse(e.calls)

    def test_activities_are_not_always_departures(self):
        samples = (
            ("写作业碰到问题，帮我看看", "help"),
            ("去开会前，能先听我把想法说完吗？", "listen"),
            ("上班前想聊聊，先听我讲完吧", "listen"),
            ("赶作业遇到瓶颈了，有什么办法？", "help"),
            ("我今天不去上课，帮我分析一下这张图", "help"),
            ("室友说“我先走啦”，她是不是不高兴？", ""),
            ("她刚才说“我想独处”，我该怎么办？", "help"),
            ("我不是要走了，刚刚只是去倒水", ""),
            ("我在写作业", ""),
            ("写作业遇到难题了", ""),
            ("明早要出门，帮我想想怎么安排", "help"),
        )
        with patch.object(policy, "CONTEXTUAL_EXIT", True):
            for text, mode in samples:
                with self.subTest(text=text):
                    intent = policy.decide_turn(text)
                    self.assertEqual(("", mode, False), (intent.exit, intent.mode, intent.quiet))
                    self.assertNotIn("道别或明确要结束", policy.build_turn_response_policy(text))

    def test_mixed_requests_leave_room_for_both_steps(self):
        text = "先听我说完，再给我两个建议"
        self.assertEqual("mixed", policy.decide_turn(text).mode)
        self.assertNotIn("别转去讲自己的故事", policy.build_turn_response_policy(text))

    def test_real_end_and_refusal_still_take_priority(self):
        for msg in ("我要去写作业了，今天先不聊了。", "先去上课啦", "我准备睡觉了",
                    "刚才还想让你帮我看看，今天先到这吧"):
            with self.subTest(msg=msg):
                self.assertEqual("ending", policy.detect_exit_intent(msg))
                self.assertTrue(policy.decide_turn(msg).quiet)
        for msg in ("我想一个人待会儿，先不聊了", "不用帮我想了，别打扰我", "“别打扰我”。"):
            self.assertEqual("refusal", policy.detect_exit_intent(msg))
            self.assertIn("space_pressure", policy.find_response_violations("别走，再聊聊？", msg))

    def test_requested_choice_is_not_overruled_by_generic_advice(self):
        text = "我去上课之前帮我选一下，蓝色和绿色哪个适合做海报底色？"
        self.assertEqual("help", policy.decide_turn(text).mode)
        self.assertIn("选择和理由", policy.build_turn_response_policy(text))
        self.assertEqual("listen", policy.decide_turn("先别帮我选，我只想说说").mode)

    def test_exit_and_style_can_be_disabled_independently(self):
        text = "写作业时碰到了问题，帮我看看"
        with patch.object(policy, "CONTEXTUAL_EXIT", False):
            self.assertEqual("ending", policy.detect_exit_intent(text))
        for enabled in (True, False):
            with patch.object(tone_samples, "FLEXIBLE_FAREWELL", enabled):
                prompt = policy.build_turn_response_policy("今天先不聊了")
                self.assertEqual(not enabled, "作业要紧" in prompt)
                self.assertIn("不挽留、不追问、不新开话题", prompt)

    def test_same_snapshot_different_style_preserves_evidence(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as folder, isolated_clock(clock):
            e = make_engine(Path(folder), False)
            self.addCleanup(e.client.close)
            e._commit_history(USER, "我想给书签画一棵树，还没决定颜色。", "我会试一试靛蓝。")
            clock.at += timedelta(days=2)
            snap = e._prepare_turn(USER, "先不聊了")
            with patch.object(tone_samples, "FLEXIBLE_FAREWELL", False):
                old, old_meta = e._assemble_messages(snap)
            with patch.object(tone_samples, "FLEXIBLE_FAREWELL", True):
                new, new_meta = e._assemble_messages(snap)
            self.assertEqual(old_meta, new_meta)
            self.assertNotEqual(old, new)
            self.assertEqual(old[:-2], new[:-2])
            self.assertIn("相隔 2 天", str(new))
            self.assertIn("还没决定颜色", str(new))
            self.assertFalse(e.calls)
