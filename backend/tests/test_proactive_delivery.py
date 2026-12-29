import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from acceptance.p1_continuity import Clock, START, USER, isolated_clock, make_engine
from proactive_service import ProactiveService, daily_window_for


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.stack.enter_context(isolated_clock(self.clock))
        self.restart()
        self.slot = 9 if daily_window_for(USER, START.date().isoformat()) == "morning" else 21
        self.clock.at = START.replace(hour=self.slot)

    def restart(self):
        self.engine = make_engine(self.root, False)
        self.stack.callback(self.engine.client.close)
        self.db = self.engine.memory_manager
        self.service = ProactiveService(self.engine, self.root)

    def event(self, text="明天面试"):
        self.clock.at = START
        self.db.store_llm_facts(USER, [dict(slot="recent_event", value=text,
                                           expires_at=self.clock.time()+5*86400)], raw="我"+text)
        self.clock.at += timedelta(days=2)
        return self.db.list_events(USER)[0]["id"]

    def test_followup_only_after_due_day(self):
        self.event()
        self.clock.at -= timedelta(days=1)
        self.assertIsNone(self.service.plan(USER))
        self.clock.at += timedelta(days=1)
        result = self.service.poll(USER)
        self.assertEqual(result["reason"], "followup")
        self.assertEqual(self.db.list_events(USER)[0]["status"], "followed")
        self.assertEqual(self.engine._get_history(USER)[0]["message_id"], result["message_id"])
        self.restart()
        self.clock.at += timedelta(days=1)
        self.assertIsNone(self.service.plan(USER))
        self.db.update_events(USER, "面试结束了")
        self.assertEqual(self.db.list_events(USER)[0]["status"], "done")

    def test_never_nudge_on_unknown_dates_or_promises(self):
        for text in ("下次排练", "明天告诉你分数"):
            self.event(text)
            self.assertIsNone(self.service.plan(USER))

    def test_time_boundaries(self):
        self.event()
        for hour, minute, expected in [(7,59,False),(8,0,True),(22,29,True),(22,30,False)]:
            self.assertEqual(bool(self.service.plan(USER, self.clock.at.replace(hour=hour, minute=minute))), expected)

    def test_concurrent_clients_single_commit(self):
        entered, resume = threading.Event(), threading.Event()
        def respond(**kw):
            entered.set()
            resume.wait(timeout=3)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="早呀。"))])
        with patch.object(self.engine.client.chat.completions,"create",side_effect=respond) as call:
            with ThreadPoolExecutor(2) as pool:
                first = pool.submit(self.service.poll, USER)
                self.assertTrue(entered.wait(2))
                self.assertIsNone(self.service.poll(USER)["message"])
                resume.set()
                self.assertTrue(first.result()["message"])
            call.assert_called_once()
        self.assertEqual(len(self.engine._get_history(USER)), 1)

    def test_different_users_generate_concurrently(self):
        other = next(str(i) for i in range(100) if daily_window_for(str(i), START.date().isoformat())
                     == daily_window_for(USER, START.date().isoformat()))
        gate = threading.Barrier(2, timeout=2)
        def respond(*args, **kw):
            gate.wait()
            return dict(message="晚上好。")
        with patch.object(self.engine, "generate_proactive_message", side_effect=respond):
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(self.service.poll, [USER, other]))
        self.assertEqual(sum(bool(r["message"]) for r in results), 2)

    def interrupted(self, change):
        def generate(*args, **kw):
            change()
            return {"message":"废弃的草稿"}
        with patch.object(self.engine,"generate_proactive_message",side_effect=generate):
            self.assertIsNone(self.service.poll(USER)["message"])
        self.assertFalse(self.engine.delivery_state(USER))
        self.assertFalse(any(r.get("source")=="proactive" for r in self.engine._get_history(USER)))
        self.assertFalse(self.service._inflight)

    def test_disable_during_generation(self):
        self.interrupted(lambda:self.engine.update_settings(USER, {"proactive_enabled":False}))
        self.assertFalse(self.engine.get_settings(USER)["proactive_enabled"])

    def test_user_starts_chat_while_generating(self):
        self.interrupted(lambda:self.engine._build_messages(USER,"刚回来"))
        self.assertTrue(self.engine._activity.get(USER))

    def test_date_change_during_generation(self):
        before = self.clock.at
        self.interrupted(lambda:setattr(self.clock,"at",before+timedelta(days=1)))
        self.assertNotEqual(self.clock.at, before)

    def test_delete_during_generation(self):
        source = self.event()
        self.interrupted(lambda:self.engine.delete_memory(USER, source))
        self.assertFalse(self.db.list_events(USER))

    def test_reschedule_during_generation(self):
        self.event()
        self.interrupted(lambda:self.db.update_events(USER,"面试改到下周三"))
        self.assertEqual(self.db.list_events(USER)[0]["revision"],1)

    def test_timeout_and_history_failure_release_quota(self):
        with patch.object(self.engine.client.chat.completions,"create",side_effect=TimeoutError):
            self.assertIsNone(self.service.poll(USER)["message"])
        with patch.object(self.engine._history,"_save",side_effect=OSError("full")):
            self.assertIsNone(self.service.poll(USER)["message"])
        self.assertFalse(self.engine._get_history(USER))
        self.assertFalse(self.engine.delivery_state(USER))
        self.assertTrue(self.service.poll(USER)["message"])

    def test_receipt_survives_cache_failure_and_restart(self):
        with patch.object(self.service,"_save",side_effect=OSError("power")):
            sent = self.service.poll(USER)
        self.restart()
        self.assertIsNone(self.service.poll(USER)["message"])
        self.assertEqual(self.engine._get_history(USER)[0]["message_id"],sent["message_id"])
        self.engine.clear_history(USER)
        self.restart()
        self.assertIsNone(self.service.plan(USER))
