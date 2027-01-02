import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from acceptance.p1_continuity import USER, make_engine
from chat_engine import TurnUnavailable
from memory_manager import MemoryManager


class MemoryEditTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.e = make_engine(self.root, False)
        self.addCleanup(self.e.client.close)
        self.db = self.e.memory_manager

    def say(self, text):
        self.db.store_facts(USER, [dict(role="user", content=text)])

    def get(self, value):
        return next(item for item in self.db.get_all_memories(USER) if item["value"] == value)

    def edit(self, item, value, kind="corrected"):
        return self.e.edit_memory(USER, item["id"], item["edit_version"], value, kind)

    def test_correction_invalidates_derived_material_and_survives_restart(self):
        old = "木雕师"
        raw = "我的职业是" + old
        self.say(raw)
        self.e._commit_history(USER, raw, "你当木雕师一定很有耐心。")
        self.e._summary_store.save(USER, raw, 1)
        item = self.get(old)
        snap = self.e._prepare_turn(USER, "我做什么工作？")
        epoch = self.db.epoch(USER)
        self.assertEqual("ok", self.edit(item, "版画师")["status"])
        with self.assertRaises(TurnUnavailable):
            self.e._assemble_messages(snap)
        self.assertIsNone(self.e._summary_store.get(USER))
        self.assertEqual("corrected", self.db._archive[USER][-1]["status"])
        self.assertEqual("user_stated", self.get("版画师")["fact_source"])
        late = self.db.store_llm_facts(USER, [dict(slot="job", value=old)], raw=raw, epoch=epoch)
        self.assertEqual("suppressed", late["status"])
        reopened = make_engine(self.root, False)
        self.addCleanup(reopened.client.close)
        reopened.memory_manager.store_llm_facts(USER, [dict(slot="job", value=old)], raw=raw)
        prompt = str(reopened._build_messages(USER, "我做什么工作？"))
        self.assertNotIn(old, prompt)
        self.assertIn("版画师", prompt)
        self.assertIn(old, str(reopened._get_history(USER)))
        self.assertEqual("版画师", reopened.memory_manager.get_slot_value(USER, "job"))

    def test_change_keeps_time_boundary_and_other_interests(self):
        self.say("我喜欢滑雪，我喜欢画画")
        before = self.get("滑雪")
        other = self.get("画画")
        self.assertEqual("ok", self.edit(before, "潜水", "superseded")["status"])
        self.db = MemoryManager(str(self.root), False)
        after = self.get("潜水")
        archived = self.db._archive[USER][-1]
        self.assertEqual("superseded", archived["status"])
        self.assertEqual(after["effective_since"], archived["valid_until"])
        self.assertEqual(after["id"], archived["superseded_by"])
        self.assertEqual("user_edit", after["origin"])
        self.assertEqual(other["id"], self.get("画画")["id"])
        self.assertNotIn("滑雪", str(self.db.get_all_memories(USER)))
        self.assertNotIn("滑雪", str(self.db.retrieve(USER, "我喜欢什么？")))

    def test_version_conflict_and_duplicate_submit(self):
        self.say("我住在苏州")
        old = self.get("苏州")
        self.assertEqual("conflict", self.db.edit_memory(USER, old["id"], "stale", "杭州", "corrected")["status"])
        self.assertEqual("conflict", self.db.edit_memory("other", old["id"], old["edit_version"],
                                                          "杭州", "corrected")["status"])
        self.assertEqual("ok", self.edit(old, "杭州")["status"])
        self.assertEqual("conflict", self.edit(old, "武汉")["status"])
        self.assertEqual("杭州", self.db.get_slot_value(USER, "location"))

    def test_disk_failure_preserves_old_value_and_retry(self):
        self.say("我喜欢滑雪")
        before = self.get("滑雪")
        path = self.root / "memory_facts.json"
        original = path.read_bytes()
        version = self.db.epoch(USER)
        with patch("memory_manager.os.replace", side_effect=OSError("disk full")):
            self.assertEqual("error", self.edit(before, "散步")["status"])
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(version, self.db.epoch(USER))
        self.assertEqual(before, self.get("滑雪"))
        self.assertEqual("ok", self.edit(before, "散步")["status"])

    def test_invalid_sensitive_or_conflicting_values_do_not_mutate(self):
        self.say("我喜欢滑雪，我喜欢画画，我讨厌跑步")
        old = self.get("滑雪")
        original = (self.root / "memory_facts.json").read_bytes()
        for value in ("滑雪", "画画", "跑步", "验证码是测试", "发烧", "密码", " ", "x"*65, "游泳\n其他"):
            with self.subTest(value=value):
                self.assertEqual("invalid", self.edit(old, value)["status"])
        self.assertEqual(original, (self.root / "memory_facts.json").read_bytes())

    def test_only_regular_facts_are_editable(self):
        self.db.set_single_fact(USER, "year", "2027")
        self.db.store_llm_facts(USER, [dict(slot="recent_event", value="明天比赛"),
                                      dict(slot="agreement", value="下周去看电影")])
        self.assertEqual(3, len(self.db.get_all_memories(USER)))
        for item in self.db.get_all_memories(USER):
            self.assertNotIn("edit_version", item)
            self.assertEqual("conflict", self.db.edit_memory(USER, item["id"], "x", "新内容", "corrected")["status"])

    def test_delete_and_explicit_reauthorization(self):
        self.say("我喜欢滑雪，我喜欢画画")
        self.edit(self.get("滑雪"), "骑车")
        target = self.get("骑车")
        self.e.delete_memory(USER, target["id"])
        self.assertEqual("invalid", self.edit(self.get("画画"), "骑车")["status"])
        self.say("我喜欢骑车")
        self.assertNotIn("骑车", str(self.db.get_all_memories(USER)))
        self.say("请重新记住我喜欢骑车")
        self.assertNotEqual(target["id"], self.get("骑车")["id"])

    def test_semantic_copy_cannot_resurrect_old_fact(self):
        self.say("我住在宁波")
        self.edit(self.get("宁波"), "泉州")
        self.db._mem0 = Mock()
        result = {"results": [{"id": "old", "memory": "用户住在宁波"}]}
        self.db._mem0.search.return_value = result
        self.db._mem0.get_all.return_value = result
        self.assertNotIn("宁波", str(self.db.get_all_memories(USER)))
        self.assertNotIn("宁波", str(self.db.retrieve(USER, "住在哪里？")))

    def test_edit_during_generation_stops_stale_output(self):
        self.say("我住在宁波")
        old = self.get("宁波")
        original = self.e.client.chat.completions.create

        def respond(**kwargs):
            self.assertEqual("ok", self.edit(old, "泉州", "superseded")["status"])
            return original(**kwargs)

        with patch.object(self.e.client.chat.completions, "create", side_effect=respond):
            self.assertEqual([], list(self.e.chat_stream(USER, "我住在哪儿？")))
        self.assertEqual([], self.e._get_history(USER))
        self.assertEqual("泉州", self.db.get_slot_value(USER, "location"))
