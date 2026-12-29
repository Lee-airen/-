import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import USER, make_engine
from response_policy import decide_turn, detect_exit_intent, proactive_paused, find_response_violations


class Continuity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = make_engine(Path(folder.name), False)
        self.addCleanup(self.engine.client.close)
        self.db = self.engine.memory_manager

    def test_pause_more_than_one_subject(self):
        history = [dict(role="user",content=text) for text in
                   ("别再提我的社团了","不想聊考试","我回来了","下午好")]
        for topic in ("社团","考试"):
            self.assertTrue(proactive_paused(history,topic))
        self.assertFalse(proactive_paused(history,"散步"))
        history.append(dict(role="user",content="继续聊社团吧"))
        self.assertFalse(proactive_paused(history,"社团"))
        self.assertTrue(proactive_paused(history,"考试"))
        self.assertTrue(decide_turn("社团活动很热闹", history).topic_paused)

    def test_stop_and_retry(self):
        for msg in ("我想独处", "我需要安静一阵","想自己静静"):
            self.assertEqual("refusal", detect_exit_intent(msg))
        for msg in ("我不想独处","我不想安静一阵"):
            self.assertFalse(detect_exit_intent(msg))
        for stream,msg in enumerate(("我想独处","先不谈画展了")):
            def create(**kwargs):
                part = SimpleNamespace(content="画展怎么了？")
                response = SimpleNamespace(choices=[SimpleNamespace(delta=part,message=part)])
                return iter([response]) if kwargs.get("stream") else response
            with patch.object(self.engine.client.chat.completions,"create",side_effect=create) as call:
                e = self.engine
                reply = "".join(e.chat_stream(USER,msg)) if stream else e.chat(USER,msg)
                self.assertEqual(2,call.call_count)
                self.assertTrue(reply)
                self.assertNotIn("画展",reply)
                self.assertFalse(e.generate_proactive_message(USER)["message"])

    def test_cancel_reopen_and_daily(self):
        def insert(raw):
            self.db.store_llm_facts(USER,[dict(slot="recent_event",value="明天画展")],raw=raw)
        insert("我明天要参加画展")
        for msg in ("不要取消画展","我不想再提画展了","画展还没结束","画展要取消吗"):
            self.assertFalse(self.db.update_events(USER,msg))
        self.assertTrue(self.db.update_events(USER,"明天画展我不再参加了"))
        insert("我明天要参加画展")
        self.assertFalse(self.db.retrieve(USER,"画展"))
        insert("我重新参加明天画展")
        events = self.db.list_events(USER)
        self.assertEqual(["cancelled","open"],[e["status"] for e in events])
        self.assertNotEqual(events[0]["id"],events[1]["id"])
        self.db.mark_followed(USER,events[1]["id"],0,events[1]["created_at"])
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="画展怎么样了？"))])
        with patch.object(self.engine.client.chat.completions,"create",return_value=response):
            self.assertFalse(self.engine.generate_proactive_message(USER,"daily")["message"])

    def test_stale_attribution(self):
        for draft in ("你前两天刚自己说的。","你不是刚说了喜欢做模型吗？","我记得，刚改的。",
                      "你自己刚说完的。"):
            self.assertIn("fact_overreach",find_response_violations(draft,"我的爱好是什么？",separated=True))
        self.assertNotIn("fact_overreach",find_response_violations(
            "你自己刚说完的。","我的爱好是什么？",separated=False))
        self.assertIn("fact_overreach",find_response_violations("你刚跟我说过。","我喜欢什么？",separated=True))
        self.assertIn("fact_overreach",find_response_violations("这是你自己刚说的。","我现在喜欢什么？",separated=True))

    def test_unconfirmed_cue_is_not_a_user_quote(self):
        self.db.store_llm_facts(USER,[dict(slot="job",value="钟表师")])
        messages = self.engine._build_messages(USER,"我做哪一行？")
        self.assertIn("钟表师",str(messages))
        self.assertNotIn("模型推断，待确认",str(messages))
        self.assertIn("求证",messages[-2]["content"])
        self.assertIn("钟表师",messages[-2]["content"])
        self.assertIn("请他确认",messages[-2]["content"])
        self.assertNotIn("猜对了吗",messages[-2]["content"])
        self.assertNotIn("缺少细节",messages[-2]["content"])
        self.assertNotIn("钟表师",messages[0]["content"])
        self.assertIn("fact_overreach",self.engine._reply_quality_violations(
            USER,"我做哪一行？","你之前说过是钟表师。"))
        self.db.store_llm_facts(USER,[dict(slot="hobby",value="武术")])
        fact = next(r for r in self.db.get_all_memories(USER) if r["slot"]=="hobby")
        self.assertEqual("model_inferred",fact["fact_source"])
        self.assertIn("fact_overreach",find_response_violations("标着待确认。","我做哪一行？"))

    def test_relationship_is_independent_of_remembered_story(self):
        for state in ("friends","secret_crush","dating"):
            self.engine.relationship_state.set_status(USER,state,reason="fixture")
            self.engine._summary_store.save(USER,"曾经和小星是恋人",1)
            self.engine._build_messages(USER,"和你聊天真开心，喜欢和你待着。")
            self.assertEqual(state,self.engine.relationship_state.get_status(USER))
