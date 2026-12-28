import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from chat_engine import ChatEngine
from fact_extractor import memory_extraction_candidate
from memory_manager import MemoryManager, _extract_facts
from memory_privacy import opt_out


class MemoryPrivacyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = temp.name
        self.db = MemoryManager(self.path, enable_mem0=False)

    def engine(self):
        with patch.dict(os.environ, {"XIAOXING_ENABLE_MEM0": "0"}):
            return ChatEngine(api_key="test", data_dir=self.path,
                              relationship_classifier=lambda *_: {})

    def say(self, text, uid="u"):
        return self.db.store_facts(uid, [dict(role="user", content=text)])

    def test_protected_turns_never_reach_extractors_or_mem0(self):
        self.db._mem0 = Mock()
        self.db._mem0.get_all.return_value = {"results": []}
        for text in ("我喜欢滑雪，但这件事别记住", "我最近在服药调整睡眠",
                     "我住在虚构路零号零室", "我的专业是园艺，不要记录",
                     "记住我的密码是测试串", "我明天去医院复诊", "我的银行卡号是示例",
                     "我喜欢小星姐的一言一行", "我喜欢拼图，验证码是示例"):
            with self.subTest(text=text):
                self.assertFalse(memory_extraction_candidate(text))
                self.assertFalse(_extract_facts(text))
                self.assertFalse(self.db.remember_places_from_text("u", text))
                self.db.store("u", [dict(role="user", content=text)])
                self.db.store_llm_facts("u", [dict(slot="hobby", value="滑雪")], raw=text)
                self.assertFalse(self.db._users["u"])
        self.db._mem0.add.assert_not_called()

    def test_explicit_opt_out_does_not_match_reminders(self):
        for text in ("别记错了", "别忘掉我的名字", "特别记住这件事", "不要忘掉我"):
            self.assertFalse(opt_out(text))
        for text in ("不要记住我喜欢滑雪", "请忘掉我喜欢滑雪", "这件事别记"):
            self.assertTrue(opt_out(text))

    def test_model_and_direct_writes_validate_values(self):
        self.db.store_llm_facts("u", [dict(slot="location", value="某路12号"),
                                      dict(slot="job", value="密码示例")])
        self.assertFalse(self.db.set_single_fact("u", "location", "一家"))
        self.assertFalse(self.db.set_single_fact("u", "location", "某路12号"))
        self.assertEqual([], self.db.get_all_memories("u"))

    def test_forget_persists_and_reauthorization_uses_new_id(self):
        self.say("我喜欢滑雪")
        old = self.db.get_all_memories("u")[0]["id"]
        self.say("我喜欢滑雪，但这件事别记住")
        self.db = MemoryManager(self.path, enable_mem0=False)
        self.say("我喜欢滑雪")
        self.db.store_llm_facts("u", [dict(slot="hobby", value="滑雪")])
        self.assertFalse(self.db.get_all_memories("u"))
        self.say("我喜欢滑雪", "other")
        self.assertTrue(self.db.get_all_memories("other"))
        self.say("请重新记住我喜欢滑雪")
        self.assertNotEqual(old, self.db.get_all_memories("u")[0]["id"])
        mark = json.loads((Path(self.path)/"memory_facts.json").read_text(encoding="utf8"))["deleted"]["u"][0]
        self.assertEqual(old, mark["memory_id"])
        self.assertEqual("explicit_user_request", mark["authorization"])

    def test_removal_redacts_shared_evidence_only(self):
        self.say("我叫小明，我喜欢滑雪")
        self.say("忘掉我喜欢滑雪")
        self.assertEqual("小明", self.db.get_slot_value("u", "name"))
        self.assertNotIn("滑雪", (Path(self.path)/"memory_facts.json").read_text(encoding="utf8"))
        self.say("我喜欢滑雪板")
        self.assertEqual(2, len(self.db.get_all_memories("u")))

    def test_deletion_invalidates_delayed_model_and_mem0_writes(self):
        self.say("我喜欢滑雪")
        epoch = self.db.epoch("u")
        self.db.delete_memory("u", self.db.get_all_memories("u")[0]["id"])
        self.db.store_llm_facts("u", [dict(slot="hobby", value="滑雪运动")], epoch=epoch)
        self.assertEqual([], self.db.get_all_memories("u"))
        self.db._mem0 = Mock()
        self.db.store_semantic("u", [dict(role="user", content="滑雪运动")], epoch=epoch)
        self.db._mem0.add.assert_not_called()

    def test_context_forget_clears_summary_and_keeps_ui(self):
        e = self.engine()
        e._commit_history("u", "我喜欢滑雪", "下次带上装备吧")
        e._store_memory_sync("u", "我喜欢滑雪", "好")
        e._summary_store.save("u", "喜欢滑雪", 1)
        e._build_messages("u", "这件事别记住")
        self.assertIsNone(e._summary_store.get("u"))
        self.assertEqual(2, len(e._get_history("u")))
        self.assertFalse(e._memory_history("u"))
        self.assertNotIn("滑雪", str(e._build_messages("u", "我喜欢什么？")))

    def test_private_turn_excluded_from_background_and_summary(self):
        e = self.engine()
        e._commit_history("u", "我明天去医院复诊", "祝顺利")
        self.assertEqual([], e._memory_history("u"))
        with patch("chat_engine.threading.Thread") as worker:
            e._store_memory_async("u", "我明天去医院复诊", "祝顺利")
            worker.assert_not_called()

    def test_wrong_place_and_real_city(self):
        self.assertNotIn("location", dict(_extract_facts("我在一家工作室做平面设计师")))
        self.assertNotIn("location", dict(_extract_facts("我在某大学读书")))
        self.assertEqual("上海", dict(_extract_facts("我在上海工作"))["location"])

    def test_equivalent_preferences_and_goals_dedup_both_orders(self):
        for i, (text, slot, value) in enumerate([
            ("我不喜欢吃香菜", "dislike", "香菜"), ("我准备长期学吉他", "goal", "长期学吉他")
        ]):
            for first in (True, False):
                uid = str((i, first))
                if first:
                    self.say(text, uid)
                self.db.store_llm_facts(uid, [dict(slot=slot, value=value)])
                if not first:
                    self.say(text, uid)
                self.assertEqual(1, len(self.db.get_all_memories(uid)))

    def test_explicit_slot_deletion_does_not_delete_other_slots(self):
        self.say("我住在上海，我老家在上海")
        self.say("不要记住我的地址")
        self.assertIsNone(self.db.get_slot_value("u", "location"))
        self.assertEqual("上海", self.db.get_slot_value("u", "hometown"))
        self.say("我住在杭州")
        self.assertEqual("杭州", self.db.get_slot_value("u", "location"))

    def test_delayed_summary_cannot_reintroduce_deleted_fact(self):
        e = self.engine()
        e._store_memory_sync("u", "我喜欢滑雪", "好")
        item = e.memory_manager.get_all_memories("u")[0]
        e.histories["u"] = [dict(role="user", content="普通话题", ts=n) for n in range(60)]
        def generate(*_):
            e.delete_memory("u", item["id"])
            return "已不应出现的旧摘要"
        with patch.object(e, "_summarize_history", side_effect=generate):
            e._run_summary_update("u")
        self.assertIsNone(e._summary_store.get("u"))

    def test_semantic_cleanup_does_not_delete_substring_matches(self):
        self.say("我喜欢滑雪")
        self.db._mem0 = Mock()
        self.db._mem0.get_all.return_value = {"results": [
            {"memory": "我喜欢滑雪", "id": "one"}, {"memory": "我喜欢滑雪板", "id": "two"}]}
        self.say("请忘掉我喜欢滑雪")
        self.db._mem0.delete.assert_called_once_with(memory_id="one")

    def test_sensitive_opt_out_is_not_a_relationship_event(self):
        e = self.engine()
        with patch.object(e, "_classify_relationship_event") as classify:
            e._build_messages("u", "我喜欢你，但这件事别记住")
            classify.assert_not_called()

    def test_deletion_during_proactive_generation_discards_reply(self):
        e = self.engine()
        e.memory_manager.store_llm_facts("u", [dict(slot="agreement", value="下棋")])
        item = e.get_memories("u")[0]
        def delayed(**kwargs):
            e.delete_memory("u", item["id"])
            from types import SimpleNamespace
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="要下棋吗"))])
        with patch.object(e.client.chat.completions, "create", side_effect=delayed):
            result = e.generate_proactive_message("u", "followup", detail=item["memory"])
        self.assertFalse(result["message"])
        self.assertEqual(e._get_history("u"), [])

    def test_deletion_filters_source_when_value_was_paraphrased(self):
        e = self.engine()
        text = "下个周一要去参加公司的入职培训"
        e._commit_history("u", text, "祝你顺利")
        e.memory_manager.store_llm_facts("u", [
            dict(slot="recent_event", value="周一公司培训")], raw=text)
        item = e.memory_manager.get_all_memories("u")[0]
        e.delete_memory("u", item["id"])
        self.assertFalse(e._memory_history("u"))
        e.memory_manager.store_llm_facts("u", [
            dict(slot="recent_event", value="周一入职培训")], raw=text)
        self.assertFalse(e.memory_manager.get_all_memories("u"))
