import json
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fact_extractor import extract_facts_with_llm
from memory_manager import MemoryManager


class EventExtractionTests(unittest.TestCase):
    def extract(self, message, *values, slot="recent_event", days=None, confidence="high"):
        payload = {"facts": [dict(slot=slot, value=v, expires_in_days=days,
                                  confidence=confidence) for v in values]}
        response = SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=json.dumps(payload)))])
        client = SimpleNamespace(chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kw: response)))
        return extract_facts_with_llm(client, "test", message)

    def test_preserve_current_issue_without_temporary_mood(self):
        facts = self.extract("又快期末了，最近有点忙", "期末临近，最近有点忙")
        self.assertEqual([f["value"] for f in facts], ["期末临近"])
        self.assertEqual(self.extract("我最近有点忙", "最近有点忙"), [])

    def test_ground_each_event_in_its_own_clause(self):
        message = "明天有场辩论比赛，下周三去面试"
        facts = self.extract(message, "辩论比赛", "周三面试")
        self.assertEqual([f["value"] for f in facts], ["明天辩论比赛", "下周三面试"])
        self.assertEqual(self.extract(message, "下周三辩论比赛", "明天面试"), [])

    def test_missing_date_is_restored_only_with_unambiguous_support(self):
        facts = self.extract("我明天参加毕业答辩", "参加毕业答辩")
        self.assertEqual(facts[0]["value"], "明天参加毕业答辩")
        self.assertEqual(self.extract("明天有比赛，后天也有比赛", "比赛"), [])
        self.assertEqual(self.extract("我的项目遇到瓶颈", "明天项目完成"), [])
        self.assertEqual(self.extract("我的项目遇到瓶颈", "下周搬家"), [])

    def test_a_followup_needs_a_subject_and_the_right_direction(self):
        good = self.extract("等成绩出来，我再告诉你", "等成绩出来告诉你", slot="agreement")
        self.assertEqual(good[0]["slot"], "agreement")
        self.assertEqual(self.extract("等成绩出来再告诉你", "提醒你查成绩",
                                      slot="agreement"), [])
        self.assertEqual(self.extract("我明天告诉你", "明天告诉你", slot="agreement"), [])
        self.assertEqual(self.extract("我明天去看电影", "明天看电影", slot="agreement"), [])

    def test_high_confidence_required_even_with_full_support(self):
        self.assertEqual(self.extract("下周要参加比赛", "下周比赛", confidence="medium"), [])

    def test_named_recipient_requires_direct_promise(self):
        for message, value, expected in [
            ("等作品完成我再给你看", "等作品完成给小星看", "等作品完成给你看"),
            ("等名单公布我再告诉你", "等名单公布告诉小星姐", "等名单公布告诉你"),
        ]:
            self.assertEqual(self.extract(message, value, slot="agreement")[0]["value"], expected)
        for message in ("等名单公布我再告诉老师", "等名单公布你提醒我", "等名单公布我不会告诉你",
                        "朋友说等名单公布再告诉你", "等名单公布再告诉你，别记"):
            self.assertFalse(self.extract(message, "等名单公布告诉小星", slot="agreement"))

    def test_day_floor_and_persistence_in_shanghai_time(self):
        monday = datetime(2026, 12, 28, 23, 59, tzinfo=ZoneInfo("Asia/Shanghai"))
        end = datetime(2027, 1, 7, tzinfo=monday.tzinfo)
        with tempfile.TemporaryDirectory() as folder, patch("time.time", return_value=monday.timestamp()) as clock:
            facts = self.extract("下周三有面试", "面试", days=1)
            self.assertEqual(facts[0]["expires_at"], end.timestamp())
            clock.return_value = (monday + timedelta(minutes=2)).timestamp()
            db = MemoryManager(folder, enable_mem0=False)
            db.store_llm_facts("u", facts, raw="下周三有面试")
            reopened = MemoryManager(folder, enable_mem0=False)
            expected = "近期事件（2026-12-28 提及）：下周三面试"
            self.assertEqual(reopened.retrieve("u", "面试"), [expected])
            self.assertEqual(reopened.get_all_memories("u")[0]["memory"], expected)
            clock.return_value = end.timestamp()
            self.assertEqual(reopened.retrieve("u", "面试"), [])

    def test_clock_and_calendar_day_survive_shortened_output(self):
        now = datetime(2026, 12, 28, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
        with patch("time.time", return_value=now.timestamp()):
            facts = self.extract("1月8日下午三点要去面试", "1月8日面试", days=2)
            self.assertEqual(facts[0]["value"], "1月8日下午三点面试")
            end = datetime(2027, 1, 9, tzinfo=now.tzinfo)
            self.assertEqual(facts[0]["expires_at"], end.timestamp())
        self.assertFalse(self.extract("明天下午三点比赛", "明天下午五点比赛"))
        self.assertFalse(self.extract("下周项目答辩", "下周项目答辩成功"))

    def test_undated_promises_have_a_bounded_default(self):
        with patch("time.time", return_value=1800000000):
            facts = self.extract("等成绩出来告诉你", "等成绩出来告诉你", slot="agreement")
            self.assertEqual(facts[0]["expires_at"], 1800000000 + 7 * 86400)
            self.assertNotIn("reference_ts", facts[0])
