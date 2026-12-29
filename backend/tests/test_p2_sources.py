import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from acceptance.p1_continuity import Clock, START, USER, isolated_clock, make_engine
from acceptance.p2_cases import queries, writes
from memory_intent import question_slots
from memory_manager import MemoryManager


class Sources(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enter = isolated_clock(self.clock)
        self.enter.__enter__()
        self.addCleanup(self.enter.__exit__, None, None, None)

    def engine(self, folder):
        e = make_engine(Path(folder),False)
        self.addCleanup(e.client.close)
        return e

    def test_independent_inputs(self):
        self.assertEqual(120,len({t for _,_,t in writes()}))
        self.assertEqual(144,len({t for _,_,_,t in queries()}))
        for q in ("你平时怎么打发时间？","我该怎么放松？","我朋友靠什么谋生？","我养成了什么习惯？"):
            self.assertFalse(question_slots(q),q)
        for q in ("我爱哪项运动？","我平时喜欢什么体育项目来着","我最喜欢哪种体育活动？"):
            self.assertEqual({"hobby"},question_slots(q))
        self.assertEqual({"dislike"},question_slots("我不喜欢哪项运动？"))
        self.assertFalse(question_slots("我最爱哪支乐队？"))

    def test_abcd_e_and_f(self):
        for group in "ABCDEF":
            with self.subTest(group=group), tempfile.TemporaryDirectory() as folder:
                self.clock.at = START
                e = self.engine(folder)
                db = e.memory_manager
                old = "鎏金工艺师"
                text = "我的工作是"+old
                db.store_llm_facts(USER,[dict(slot="school",value="金属工艺")])
                if group in "ABF":
                    e._commit_history(USER,text,"听起来很有意思")
                if group in "ACF":
                    e._summary_store.save(USER,text,self.clock.time())
                if group in "ADF":
                    e._store_memory_sync(USER,text,"好")
                if group == "F":
                    epoch = db.epoch(USER)
                    self.clock.at += timedelta(seconds=20)
                    e._store_memory_sync(USER,"我现在的工作是壁画师","好")
                    db.store_llm_facts(USER,[dict(slot="job",value=old)],epoch=epoch)
                self.clock.at += timedelta(days=90)
                e = self.engine(folder)
                with patch("chat_engine.select_recall_fact", return_value=None):
                    msgs = e._build_messages(USER,"我靠什么谋生？")
                self.assertEqual(group in "ABCD", old in str(msgs))
                self.assertEqual(group in "AC", any("较早对话摘要" in m["content"] and old in m["content"]
                                                      for m in msgs))
                self.assertEqual(group in "AD", any(old == r["value"] for r in
                                 e._turn_meta[USER]["memory_context"]["selected"]))
                if group == "F":
                    self.assertIn("壁画师",str(msgs))
                    db = e.memory_manager
                    current = next(f for f in db.get_all_memories(USER) if f["slot"]=="job")
                    db.delete_memory(USER,current["id"])
                    again = self.engine(folder)
                    prompt = str(again._build_messages(USER,"我靠什么谋生？"))
                    self.assertNotIn("壁画师",prompt)
                    self.assertNotIn(old,prompt)

    def test_rollover_cadence_and_competing_items(self):
        for i in range(42,48):
            with tempfile.TemporaryDirectory() as folder:
                e = self.engine(folder)
                db = e.memory_manager
                db.store_llm_facts(USER,[dict(slot="hobby",value="制作珐琅")])
                for n in range(i-1):
                    e._commit_history(USER,"嗯","好")
                with patch.object(e,"_maybe_update_summary"):
                    e._build_messages(USER,"记得我有空会做什么吗？")
                selected = e._turn_meta[USER]["memory_context"]["selected"]
                self.assertTrue(any(r["value"]=="制作珐琅" and "structured" in r["sources"]
                                    for r in selected),i)

    def test_ninety_day_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            db = MemoryManager(folder, False)
            rows = [dict(slot="goal",value="学编曲"),dict(slot="hobby",value="印章设计")]
            db.store_llm_facts(USER, rows)
            ids = {r["id"] for r in db.get_all_memories(USER)}
            self.clock.at += timedelta(days=90)
            db = MemoryManager(folder,False)
            self.assertEqual(ids,{r["id"] for r in db.get_all_memories(USER)})
            db.store_llm_facts(USER,[dict(slot="recent_event",value=f"周末活动{i}") for i in range(10)])
            self.assertIn("印章设计",db.retrieve(USER,"周末有空我一般做什么？",8)[0])
