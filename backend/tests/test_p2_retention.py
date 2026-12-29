import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fact_extractor import memory_extraction_candidate
from memory_manager import MemoryManager, _extract_facts


class Retention(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = folder.name
        self.restart()

    def restart(self):
        self.db = MemoryManager(self.path, False)

    def say(self, text):
        return self.db.store_facts("u", [dict(role="user", content=text)])

    def insert(self, slot, *values, **kwargs):
        return self.db.store_llm_facts("u", [dict(slot=slot, value=v, **kwargs) for v in values])

    def values(self):
        return {r["value"] for r in self.db.get_all_memories("u")}

    def test_natural_gate_and_negatives(self):
        for text in ("假日我常常去游泳", "我每周日都去练书法", "素描是我多年的消遣",
                     "山药我总是吃不惯", "我一向反感烟味", "下周三要做进度汇报"):
            self.assertTrue(memory_extraction_candidate(text), text)
        for text in ("室友每周都去游泳", "假如我喜欢航模", "我偶尔试试滑冰",
                     "我喜欢滑冰是剧本里的话", "我只是今天不想吃豆腐", "我想喝水"):
            self.assertFalse(_extract_facts(text), text)
        for text in ("我喜欢葡萄，这条别放进记忆", "别把我喜欢羽毛球的事放进记忆"):
            self.assertFalse(memory_extraction_candidate(text))
            self.say(text)
            self.assertFalse(self.values())

    def test_pressure(self):
        self.insert("dislike","不吃海带")
        self.assertNotIn("不喜欢：不吃",self.db.get_all_memories("u")[0]["memory"])
        self.db.clear_memories("u")
        self.say("我计划学日语")
        self.insert("agreement", "周三一起看书", expires_at=time.time()+86400)
        self.insert("recent_event", "明天去参赛", expires_at=time.time()+86400)
        self.insert("hobby", *(f"收藏画册{i}" for i in range(196)))
        self.assertEqual(199, len(self.values()))
        self.say("我喜欢皮划艇")
        self.assertEqual(200, len(self.values()))
        self.say("我喜欢游泳")
        self.insert("hobby", *(f"收藏小人书{i}" for i in range(210)))
        self.db.set_single_fact("u","year","2030")
        self.restart()
        self.assertEqual(200, len(self.values()))
        self.assertTrue({"学日语","周三一起看书","明天去参赛","2030"} <= self.values())

    def test_protected_only_and_expired(self):
        self.db.MAX_FACTS_PER_USER = 2
        self.insert("goal", "学高数","练口琴")
        for r in (self.say("我喜欢滑翔"), self.insert("goal","练声乐")):
            self.assertEqual(("capacity",0), (r["status"],r["memories_added"]))
        self.assertFalse(self.db.set_single_fact("u","job","编辑"))
        self.assertEqual({"学高数","练口琴"}, self.values())
        self.assertFalse(self.insert("agreement","昨天去爬山",expires_at=10)["memories_added"])
        self.restart()
        self.assertEqual({"学高数","练口琴"}, self.values())

    def test_correction_blocks_inflight_work(self):
        self.say("我喜欢潜泳")
        old = self.db.epoch("u")
        self.say("我现在不喜欢潜泳了")
        self.db.store_llm_facts("u",[dict(slot="hobby",value="潜泳")],epoch=old)
        self.restart()
        self.assertEqual(["dislike"],[f["slot"] for f in self.db.get_all_memories("u")])
        self.assertTrue(self.db.outdated("u","以前说喜欢潜泳",at=1))

    def test_legacy_reload_interrupted_save_and_rollback(self):
        path = Path(self.path)/"memory_facts.json"
        path.write_text(json.dumps({"users":{"u":[dict(slot="hobby",value="露营",ts=1,id="old")]}}),
                        encoding="utf8")
        self.restart()
        self.say("我计划系统学习手语")
        with patch("memory_manager.os.replace", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                self.say("我喜欢折扇")
        self.assertEqual({"露营","系统学习手语"},self.values())
        self.db.delete_memory("u","old")
        self.restart()
        self.say("我喜欢露营")
        self.assertEqual({"系统学习手语"},self.values())
        self.say("请重新记住我喜欢露营")
        self.assertIn("露营",self.values())
