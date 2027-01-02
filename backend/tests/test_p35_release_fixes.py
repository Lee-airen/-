"""Regression fixtures from the first sealed run, plus independent counterexamples."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from acceptance.p1_continuity import USER, make_engine
from chat_engine import DraftRejected, TurnUnavailable
from draft_limit import parse_limit
from response_policy import find_response_violations


class ReleaseFixes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.e = make_engine(Path(folder.name), False)
        self.addCleanup(self.e.client.close)
        self.e._store_memory_async = lambda *args: None

    def run_drafts(self, stream, text, drafts):
        uid = USER + str(stream)
        answers = iter(drafts)

        def create(**kwargs):
            answer = next(answers)
            if kwargs.get("stream"):
                return (SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=c))])
                        for c in answer)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])

        with patch.object(self.e.client.chat.completions, "create", side_effect=create) as call:
            reply = ("".join(self.e.chat_stream(uid, text)) if stream else self.e.chat(uid, text))
        self.assertEqual(reply, self.e._get_history(uid)[-1]["content"])
        self.assertEqual(len(drafts), call.call_count)
        return reply

    def test_quoted_notice_without_count_or_commentary(self):
        message = "现在帮我写一句不超过二十字的换乘提示。"
        body = "请前往换乘通道，按指示牌前往站台。"
        for stream in (False, True):
            self.assertEqual(body, self.run_drafts(stream, message, [f"“{body}”十四个字，够礼貌也清楚。"]))

    def test_rewrite_before_first_visible_chunk(self):
        for stream in (False, True):
            self.assertEqual("请轻关门。", self.run_drafts(
                stream, "帮我写一句门口的提示，最多五个字。", ["请进门以后轻轻关门。", "请轻关门。"]))

    def test_two_invalid_drafts_do_not_enter_history(self):
        for stream in (False, True):
            with self.assertRaises(DraftRejected):
                self.run_drafts(stream, "帮我写一句十字以内的祝福。", ["祝你顺利。加油！", "愿你每天都有阳光照进窗户。"])
            self.assertEqual([], self.e._get_history(USER + str(stream)))

    def test_thanks_without_an_unrequested_promise(self):
        for stream in (False, True):
            self.assertEqual("谢谢你帮忙。", self.run_drafts(
                stream, "想谢谢他，帮我写一句吧。", ["那就简单说一句：谢谢你帮忙。"]))
            self.assertEqual("谢谢你替我拿快递。", self.run_drafts(
                stream, "想谢谢同事代拿快递，帮我写一句吧。",
                ["谢谢啊，改天请你吃饭。", "“谢谢你替我拿快递。"]))
            self.assertEqual("谢谢你，明天请你吃饭。", self.run_drafts(
                stream, "帮我写一句谢谢他，明天请他吃饭。", ["谢谢你，明天请你吃饭。"]))

    def test_scope_and_counting(self):
        for msg in ("写个不少于十字的标题", "昨天写了三十字。", "写两句每句不超过八字", "我写作业还差20字。",
                    "我昨天写了二十字以内的标语。", "先别写，最多五个字。", "写个六百二十字以内的总结"):
            self.assertIsNone(parse_limit(msg))
        self.assertEqual(120, parse_limit("帮我写一百二十字以内的摘要。").maximum)
        self.assertEqual(203, parse_limit("再写一份总结，最多两百零三字。").maximum)
        self.assertIsNone(parse_limit("写一句，最多4个字").body("请关门啦。"))
        self.assertEqual("请关门啦。", parse_limit("写一句，最多4个字，标点不算").body("请关门啦。"))

    def test_activity_does_not_imply_a_consequence(self):
        bad = "我这边光顾着跟颜料较劲，都没抬头看天。"
        context = "在跟颜料较劲，它非要趴在我画纸上，赶都赶不走。"
        self.assertIn("unsupported_consequence", find_response_violations(
            bad, "她拍到流星了。", life_evidence=context))
        for reply in ("我这边光顾着跟颜料较劲。", "如果我忙着看书，忘了吃饭怎么办？",
                      "你说“我忙着拍照，错过了末班车”。"):
            self.assertNotIn("unsupported_consequence", find_response_violations(reply, "嗯。"))
        other = "我忙着整理谱子，错过了末班车。"
        self.assertNotIn("unsupported_consequence", find_response_violations(other, "嗯。", life_evidence=other))
        self.assertNotIn("unsupported_consequence", find_response_violations(other, "写一段对白", mode="draft"))
        for stream in (False, True):
            self.assertEqual("拍到了呀，真好。", self.run_drafts(
                stream, "同学拍到了流星。", [other, "拍到了呀，真好。"]))

    def test_safe_prefix_survives_rejected_activity(self):
        draft = "还拍到流星了，真好啊。我这边光顾着跟颜料较劲，都没抬头看天。"
        for stream in (True, False):
            reply = self.run_drafts(stream, "同学观星结束了，她拍到了流星。",
                                    [draft] if stream else [draft, draft])
            self.assertEqual("还拍到流星了，真好啊。", reply)

    def test_matching_outcome_needs_matching_activity_in_one_source(self):
        reply = "我忙着装订册子，连午饭都忘了吃。"
        for source in ("我忙着修鞋，连午饭都忘了吃。", "装订册子。\n我赶车连午饭都忘了吃。"):
            self.assertIn("unsupported_consequence", find_response_violations(
                reply, "今天忙吗？", life_evidence=source))
        for text in (reply, "我忙着装订册子，没想到这么有趣。"):
            self.assertNotIn("unsupported_consequence", find_response_violations(
                text, "今天忙吗？", life_evidence=reply))

    def test_rejected_draft_reuses_one_logical_turn(self):
        for stream in (True, False):
            uid = str(stream)
            msg = "给旧书摊写一句标语，最多六个字。"
            def create(**kwargs):
                part = SimpleNamespace(content="把时光留在旧书页里。")
                result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                return iter([result]) if kwargs.get("stream") else result
            mood = self.e.emotion_manager
            with patch.object(mood, "prepare_turn", wraps=mood.prepare_turn) as prepare:
                with patch.object(self.e.client.chat.completions, "create", side_effect=create) as calls:
                    with self.assertRaises(DraftRejected):
                        if stream:
                            list(self.e.chat_stream(uid, msg, turn_id="ad"))
                        else:
                            self.e.chat(uid, msg, turn_id="ad")
                self.assertEqual(2, calls.call_count)
                self.assertEqual([], self.e._get_history(uid))
                with self.assertRaises(TurnUnavailable):
                    self.e.chat(uid, "换个内容", turn_id="ad", retry=True)
                part = SimpleNamespace(content="旧书新缘。")
                result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                with patch.object(self.e.client.chat.completions, "create",
                                  return_value=result if stream else iter([result])):
                    if stream:
                        answer = self.e.chat(uid, msg, turn_id="ad", retry=True)
                    else:
                        answer = "".join(self.e.chat_stream(uid, msg, turn_id="ad", retry=True))
                self.assertEqual("旧书新缘。", answer)
                self.assertEqual(1, prepare.call_count)
                self.assertEqual(2, len(self.e._get_history(uid)))
                self.assertNotIn(uid, self.e._retry_turns)

    def test_clear_while_rewriting_disallows_retry(self):
        uid, msg = "cleared", "写一句提醒，限四字。"
        def create(**kw):
            part = SimpleNamespace(content="请把书放回原来的位置。")
            result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
            if kw.get("stream"):
                return iter([result])
            self.e.clear_history(uid)
            return result
        with patch.object(self.e.client.chat.completions, "create", side_effect=create):
            with self.assertRaises(TurnUnavailable):
                list(self.e.chat_stream(uid, msg, turn_id="notice"))
        self.assertEqual([], self.e._get_history(uid))
        self.assertNotIn(uid, self.e._retry_turns)

    def test_alternate_lengths_and_annotation(self):
        for text in ("写一句，八字以内，标点符号不计入", "写一行，最多8个字，不含标点"):
            limit = parse_limit(text)
            self.assertEqual("天色向晚，请带好伞。", limit.body("天色向晚，请带好伞。"))
            self.assertIsNone(limit.body("请带伞（3字）"))
            self.assertIsNone(limit.body("天色向晚，请带好雨伞。"))
