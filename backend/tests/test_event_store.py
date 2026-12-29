import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from acceptance.p1_continuity import Clock, START, isolated_clock
from event_store import date_window, transition
from memory_manager import MemoryManager


class EventTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        stack.enter_context(isolated_clock(self.clock))
        self.db = MemoryManager(self.root, False)

    def add(self, value="明天排练", **kw):
        fact = dict(slot="recent_event", value=value, expires_at=self.clock.time()+6*86400)
        fact.update(kw)
        self.db.store_llm_facts("u", [fact], raw="我要"+value)

    def test_unknown_date_and_waiting(self):
        self.add("陶笛排练")
        self.add("明天告诉你结果", slot="agreement")
        a, b = self.db.list_events("u")
        self.assertIsNone(a["window"])
        self.assertEqual(b["kind"], "waiting")
        self.assertEqual(transition(a, None, a["valid_until"])["status"], "expired")
        self.assertEqual(a["status"], "open")

    def test_explicit_closure_and_reload(self):
        for word in ["明天排练", "别提排练了", "还没结束", "排练取消了吗？", "排练还没结束"]:
            self.add()
            self.assertFalse(self.db.update_events("u", word))
        self.assertTrue(self.db.update_events("u", "排练结束了，已经顺利演完了。"))
        reopened = MemoryManager(self.root, False)
        self.assertEqual(reopened.list_events("u")[0]["status"], "done")
        self.assertFalse(reopened.retrieve("u", "明天的排练"))
        self.assertFalse(reopened.get_all_memories("u"))

    def test_two_dates_and_cancel(self):
        self.add()
        self.add("后天排练")
        self.assertFalse(self.db.update_events("u", "排练取消了"))
        self.assertTrue(self.db.update_events("u", "明天排练取消了"))
        self.assertEqual([r["status"] for r in self.db.list_events("u")], ["cancelled", "open"])
        self.assertEqual(self.db.get_all_memories("u")[0]["value"], "后天排练")

    def test_reschedule_and_forget(self):
        self.add()
        old = self.db.list_events("u")[0]
        self.db.mark_followed("u", old["id"], 0, self.clock.time())
        self.assertTrue(self.db.update_events("u", "排练改到下周一"))
        new = self.db.list_events("u")[0]
        self.assertEqual(old["id"], new["id"])
        self.assertEqual(new["revision"], 1)
        self.assertEqual(new["status"], "open")
        self.assertIsNone(new["followed_at"])
        self.assertEqual(new["window"][0], START.replace(hour=0).timestamp()+7*86400)
        self.assertNotIn("明天", new["content"])
        self.assertTrue(self.db.suppressed("u", "我要明天排练", at=self.clock.time()-1))
        self.assertFalse(self.db.suppressed("u", "我要明天排练"))
        self.assertEqual(len(self.db.get_all_memories("u")), 1)
        self.assertEqual(self.db.forget("u", "不要记住排练"), 1)
        self.assertFalse(MemoryManager(self.root, False).list_events("u"))

    def test_interrupted_replace(self):
        self.add()
        with patch("memory_manager.os.replace", side_effect=OSError("power")):
            with self.assertRaises(OSError):
                self.db.update_events("u", "排练取消了")
        for db in (self.db, MemoryManager(self.root, False)):
            self.assertEqual(db.list_events("u")[0]["status"], "open")

    def test_legacy_and_disabled_read(self):
        self.add()
        file = self.root/"memory_facts.json"
        data = json.loads(file.read_text(encoding="utf8"))
        self.assertNotIn("排练", json.dumps(data.pop("events"), ensure_ascii=False))
        file.write_text(json.dumps(data), encoding="utf8")
        db = MemoryManager(self.root, False)
        self.assertFalse(db.list_events("u"))
        self.assertEqual(db.get_all_memories("u")[0]["value"], "明天排练")
        self.assertFalse(db.update_events("u", "排练结束了"))

    def test_expiry_privacy_and_delete(self):
        self.add("明天答辩", confidence="low")
        self.add("密码1234")
        self.assertFalse(self.db.list_events("u"))
        self.add()
        source = self.db.list_events("u")[0]["source_memory_id"]
        epoch = self.db.epoch("u")
        self.db.delete_memory("u", source)
        self.db.store_llm_facts("u", [dict(slot="recent_event",value="明天排练")],epoch=epoch)
        self.assertFalse(MemoryManager(self.root, False).list_events("u"))
        self.add("周五考试")
        self.clock.at += timedelta(days=7)
        self.assertEqual(self.db.list_events("u")[0]["status"], "expired")
        self.assertFalse(self.db.get_all_memories("u"))

    def test_no_unreliable_deadline(self):
        for text in ["明年春天", "晚点面试", "2月31日", "明天或后天"]:
            self.assertIsNone(date_window(text, self.clock.time()))

    def test_wrong_date_and_conditional_never_close_an_event(self):
        self.add("明天面试")
        for text in ("后天面试取消了", "等面试结束了再告诉你", "我的朋友的面试通过了"):
            self.assertFalse(self.db.update_events("u", text))
        self.assertTrue(self.db.update_events("u","面试通过了"))
