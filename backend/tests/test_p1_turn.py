import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import Clock, USER, isolated_clock, make_engine
from memory_context import build_memory_context
from response_policy import build_turn_response_policy, decide_turn, proactive_paused, find_response_violations
from fact_extractor import _ground_event
from memory_manager import _extract_facts
from session_handoff import build_session_handoff_hint


class TurnTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        clock = Clock()
        scope = isolated_clock(clock)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.engine = make_engine(Path(folder.name), False)
        self.addCleanup(self.engine.client.close)
        self.now = clock.time()
        self.history = [dict(role="user", content="明天要去排练", ts=self.now-10800)]

    def test_stop_everywhere(self):
        for msg in ("我想一个人待会儿。", "我想静静", "我想自己待一会儿", "别提排练了", "我先走了"):
            with self.subTest(msg=msg):
                self.assertFalse(build_session_handoff_hint(self.history, self.now, user_message=msg))
                ctx = build_memory_context(msg, self.now, self.history, session_handoff_candidate="旧的提示")
                self.assertFalse(ctx["selected"])
                policy = build_turn_response_policy(msg, handoff_hint="旧的提示", recall_hint="旧的提示")
                self.assertNotIn("旧的提示", policy)

    def test_topic_boundary_survives_generic_return(self):
        history = self.history + [dict(role="user", content="别提排练了", ts=self.now-10000)]
        for msg in ("我回来了", "早上好"):
            ctx = build_memory_context(msg, self.now, history, session_handoff_candidate="昨天的排练")
            self.assertFalse(ctx["selected"])
        self.assertFalse(build_memory_context("我们继续聊排练吧", self.now, history)["diagnostics"]["quiet"])

    def test_proactive_refusal(self):
        self.engine._commit_history(USER, "我想自己待会儿", "好")
        self.assertFalse(self.engine.generate_proactive_message(USER)["message"])

    def test_friend_shy(self):
        self.engine.relationship_state.set_status(USER, "friends", reason="fixture")
        msgs = self.engine._build_messages(USER, "我喜欢你")
        text = "\n".join(m["content"] for m in msgs)
        self.assertIn("以朋友相处", text)
        self.assertNotIn("要真诚地接受他的亲近", text)

    def test_interaction(self):
        for msg, signal in [("先听我说，不用给建议", "先倾听"), ("帮我想两个办法", "具体建议"),
                            ("刚才终于吹顺了！", "报喜"), ("你也这么想吧？", "自己的判断")]:
            self.assertIn(signal, build_turn_response_policy(msg))

    def test_old_session_is_not_just_now(self):
        self.engine.histories[USER] = self.history
        messages = self.engine._build_messages(USER, "我回来了")
        self.assertIn("已隔了一段时间", "".join(m["content"] for m in messages))
        self.assertIn("fact_overreach", self.engine._reply_quality_violations(
            USER, "我回来了", "比刚才好多了。"))
        self.assertNotIn("fact_overreach", find_response_violations(
            "你刚才说的那段不错。", "刚才排练了", separated=True))

    def test_declined_suggestion_is_not_request(self):
        self.assertNotIn("具体建议", build_turn_response_policy("先不用帮我想办法，我只是想说说。"))
        self.assertNotEqual("share", decide_turn("终于还是失败了").mode)
        self.assertNotEqual("return", decide_turn("外卖来了").mode)
        self.assertFalse(decide_turn("我不想一个人待着").exit)

    def test_topic_reopens_only_from_user(self):
        history = [dict(role="user", content="别提社团了"), dict(role="assistant", content="社团")]
        self.assertTrue(decide_turn("继续聊电影吧", history).topic_paused)
        history.append(dict(role="user", content="早上好"))
        self.assertTrue(proactive_paused(history, "今天社团开会"))
        self.assertFalse(proactive_paused(history, "明天去旅行"))
        history.append(dict(role="user", content="社团有消息了"))
        self.assertFalse(decide_turn("早上好", history).topic_paused)

    def test_pressure_rejected_in_both_paths_and_on_retry(self):
        for stream in (False, True):
            def create(**kwargs):
                part = SimpleNamespace(content="为什么要走？")
                response = SimpleNamespace(choices=[SimpleNamespace(delta=part, message=part)])
                return iter([response]) if kwargs.get("stream") else response
            with patch.object(self.engine.client.chat.completions, "create", side_effect=create) as call:
                msg = "让我一个人静静。"
                reply = ("".join(self.engine.chat_stream(USER, msg)) if stream else self.engine.chat(USER, msg))
                self.assertEqual(call.call_count, 2)
                self.assertNotIn("？", reply)
                self.assertEqual(self.engine._get_history(USER)[-1]["source"], "fallback")

    def test_good_news_keeps_tone_after_failed_rewrite(self):
        def create(**kwargs):
            part = SimpleNamespace(content="你忙了好几个小时。")
            response = SimpleNamespace(choices=[SimpleNamespace(delta=part, message=part)])
            return iter([response]) if kwargs.get("stream") else response
        with patch.object(self.engine.client.chat.completions, "create", side_effect=create):
            msg = "好消息，项目终于完成了！"
            for reply in [self.engine.chat(USER, msg), "".join(self.engine.chat_stream(USER, msg))]:
                self.assertIn("开心", reply)
                self.assertNotIn("小时", reply)

    def test_deleted_source_invalidates_chat_and_stream(self):
        for i in range(2):
            db = self.engine.memory_manager
            uid = str(i)
            db.store_llm_facts(uid, [dict(slot="recent_event", value="周五比赛")])
            source = db.list_events(uid)[0]["id"]
            def delayed(**kwargs):
                self.engine.delete_memory(uid, source)
                part = SimpleNamespace(content="你周五比赛。")
                response = SimpleNamespace(choices=[SimpleNamespace(delta=part, message=part)])
                return iter([response]) if kwargs.get("stream") else response
            with patch.object(self.engine.client.chat.completions, "create", side_effect=delayed):
                reply = (self.engine.chat(uid,"有安排吗") if i else
                         "".join(self.engine.chat_stream(uid,"有安排吗")))
                self.assertFalse(reply)
                self.assertEqual(self.engine._get_history(uid), [])

    def test_no_unearned_upgrade(self):
        self.engine.relationship_state.set_status(USER, "friends", reason="fixture")
        self.engine._build_messages(USER, "我喜欢你")
        self.assertIn("relationship_overreach", self.engine._reply_quality_violations(
            USER, "我喜欢你", "我们现在是恋人。"))

    def test_single_event_cannot_be_promoted_by_extractor(self):
        for negative in ("我计划去学校", "我在复习课文", "我在申请请假", "我准备开一次会"):
            self.assertNotIn("goal", dict(_extract_facts(negative)))
        msg = "我在准备周五的答辩。"
        self.assertNotIn("goal", dict(_extract_facts(msg)))
        db = self.engine.memory_manager
        db.store_llm_facts(USER, [dict(slot="goal", value="拿到学位")], raw=msg)
        self.assertFalse(db.get_all_memories(USER))

    def test_dated_step_cannot_borrow_target(self):
        raw = "我计划长期学习雕塑，明天参加比赛。"
        self.assertEqual("明天参加比赛", _ground_event(raw, "明天参加雕塑比赛", "recent_event"))

    def test_assistant_interpretation_is_not_user_evidence(self):
        history = [dict(role="user", content="收到回信了"), dict(role="assistant", content="这么快，挺开心吧？")]
        reply = "你刚才说收到回信很开心。"
        self.assertIn("fact_overreach", find_response_violations(reply, "嗯", history=history))
        history.append(dict(role="user", content="对，我很开心"))
        self.assertNotIn("fact_overreach", find_response_violations(reply, "嗯", history=history))

    def test_post_commit_check_never_uses_draft_as_evidence(self):
        question = "你记得我怎么放松吗？"
        self.engine._build_messages(USER, question)
        reply = "你说读书的时候很高兴。"
        check = self.engine._reply_quality_violations
        self.assertIn("fact_overreach", check(USER, question, reply))
        self.engine._commit_history(USER, question, reply)
        self.assertIn("fact_overreach", check(USER, question, reply))
        self.assertIn("fact_overreach", check(USER, question, "你忙了一整天。"))

    def test_evidence_distinguishes_extracted_and_inferred(self):
        db = self.engine.memory_manager
        db.store_llm_facts(USER, [dict(slot="hobby", value="打鼓"), dict(slot="hobby", value="作曲")],
                           raw="平时我总会打鼓。")
        sources = {r["value"]: r["fact_source"] for r in db.get_all_memories(USER)}
        self.assertEqual(sources, {"打鼓": "model_extracted", "作曲": "model_inferred"})
