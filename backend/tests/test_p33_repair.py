"""No live requests. The first two fixtures reproduce P33-10 and P33-11."""
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import Clock, isolated_clock, make_engine


ADVICE = [("我一到台上就忘记开场白。", "要不要我给你一点建议？")]
PODCAST = [("第一期播客做什么？", "我提议采访一位漆器师傅。"),
           ("我倒想采访老唱片店的老板，还没定。", "两种都值得想想。")]


class RepairTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = Clock()
        scope = isolated_clock(self.clock)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.e = make_engine(Path(folder.name), False)
        self.addCleanup(self.e.client.close)
        self.e._store_memory_async = lambda *args: None
        self.uid = 0

    def replay(self, history, text, drafts, stream, hours=0):
        self.uid += 1
        uid = str(self.uid)
        for pair in history:
            self.e._commit_history(uid, *pair)
        self.clock.at += timedelta(hours=hours)
        calls = []

        def create(**kw):
            calls.append(kw)
            draft = drafts[min(len(calls), len(drafts)) - 1]
            if kw.get("stream"):
                return (SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=c))])
                        for c in draft)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=draft))])

        with patch.object(self.e.client.chat.completions, "create", side_effect=create):
            result = "".join(self.e.chat_stream(uid, text)) if stream else self.e.chat(uid, text)
        self.assertEqual(result, self.e._get_history(uid)[-1]["content"])
        self.assertEqual(2 * len(history) + 2, len(self.e._get_history(uid)))
        return result, calls, self.e._turn_meta[uid]

    def test_repair_permission_and_reversed_attribution(self):
        for stream in (True, False):
            for history, text, bad, good, hours in (
                (ADVICE, "可以了。", "嗯，那就好。上台这会儿还紧张吗？",
                 "先写一张提示卡，只留开头的三个词。", 0),
                (PODCAST, "采访漆器师傅是谁提的？",
                 "是你提的呀，上次说到第一期播客做什么，我脑子里刚好想到漆器师傅，就这么说了。",
                 "是我提的，你提的是老唱片店的老板。", 48),
            ):
                with self.subTest(stream=stream, text=text):
                    reply, calls, _ = self.replay(history, text, [bad, good], stream, hours)
                    self.assertEqual(2, len(calls))
                    self.assertEqual(good, reply)
                    self.assertEqual(text, calls[-1]["messages"][-1]["content"])

    def test_new_topics_both_directions_and_second_failure(self):
        for history, bad, owner, expected in (
            ([("我建议给屋顶铺青瓦。", "颜色挺好。")], "是我先提的。", "user", "你"),
            ([("屋顶用什么？", "我提议给屋顶铺青瓦。")], "是你先提的。", "assistant", "我"),
        ):
            for stream in (False, True):
                result, calls, meta = self.replay(history, "给屋顶铺青瓦是谁提的？", [bad], stream, 24)
                self.assertEqual(owner, meta["proposal_owner"])
                self.assertEqual(2, len(calls))
                self.assertIn(expected, result)
                self.assertNotEqual(bad, result)
                self.assertEqual("fallback", self.e._get_history(str(self.uid))[-1]["source"])

    def test_ambiguous_and_reported_proposals_do_not_prove_authorship(self):
        for prior in ([("我提议画风筝。", "我也提议画风筝。")],
                      [("他说“我提议画风筝”。", "挺好。")],
                      [("如果我提议画风筝呢？", "可以考虑。")],
                      [("我提议画风车。", "好呀。")],
                      [("我喜欢画风筝。", "我提议画风筝。")]):
            result, calls, meta = self.replay(prior, "画风筝是谁提的？", ["我还不能确定。"], True)
            self.assertFalse(meta["proposal_owner"])
            self.assertEqual(1, len(calls))
            self.assertEqual("我还不能确定。", result)

    def test_advice_can_follow_acknowledgement_or_be_a_suggestion_question(self):
        for good in ("好。把提纲放在台下正中间，先看一眼再讲。",
                     "要不要试试把首句写在小卡片上？", "你要讲几分钟？我得先知道时间才能帮你安排。"):
            reply, calls, _ = self.replay(ADVICE, "可以", [good], True)
            self.assertEqual(1, len(calls))
            self.assertEqual(good, reply)

    def test_only_explicitly_accepted_advice_is_checked(self):
        history = [("我做面包总是发不起来。", "要不要我给你一个办法？")]
        good = "先确认酵母还有效，再看室温够不够。"
        result, calls, _ = self.replay(history, "好呀。", ["嗯。你还担心吗？", good], True)
        self.assertEqual((good, 2), (result, len(calls)))
        for previous, text in ((history, "够了。"), ([("我想听音乐。", "放点钢琴曲吧。")], "好。")):
            result, calls, _ = self.replay(previous, text, ["好。"], True)
            self.assertEqual(("好。", 1), (result, len(calls)))

    def test_asking_user_for_advice_does_not_reverse_the_roles(self):
        prior = [("我有一个点子。", "你可以给我一些建议吗？")]
        result, calls, meta = self.replay(prior, "好。", ["好。"], True)
        self.assertFalse(meta["accepted_advice"])
        self.assertEqual(("好。", 1), (result, len(calls)))

    def test_owner_first_and_accurate_answer_no_rewrite(self):
        prior = [("我建议用竹片编灯罩。", "这个材质不错。")]
        result, calls, meta = self.replay(prior, "上次谁提议用竹片编灯罩的？", ["你提的呀。"], True, 24)
        self.assertEqual("user", meta["proposal_owner"])
        self.assertEqual(("你提的呀。", 1), (result, len(calls)))

    def test_invalidation_while_checking_does_not_rewrite_or_leak(self):
        for clear in (False, True):
            uid = str(clear)
            self.e._commit_history(uid, *ADVICE[0])
            stopped = False

            def chunks():
                nonlocal stopped
                part = SimpleNamespace(content="好。")
                yield SimpleNamespace(choices=[SimpleNamespace(delta=part)])
                if clear:
                    self.e.clear_history(uid)
                else:
                    stopped = True
                yield SimpleNamespace(choices=[SimpleNamespace(delta=part)])

            with patch.object(self.e.client.chat.completions, "create", return_value=chunks()) as call:
                result = list(self.e.chat_stream(uid, "可以了。", should_stop=lambda: stopped))
            self.assertFalse(result)
            self.assertEqual(1, call.call_count)
            self.assertFalse(self.e._turn_diag[uid]["retried"])
            if clear:
                self.assertFalse(self.e._get_history(uid))
