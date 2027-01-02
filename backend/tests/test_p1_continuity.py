import json
import shutil
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from acceptance.p1_continuity import START, run
from acceptance.p1_report import read_suite, report
from proactive_service import ProactiveService


class ContinuityTests(unittest.TestCase):
    def test_isolated_replay_and_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, other, out = (Path(tmp)/s for s in ("base-v1", "next-v2", "review"))
            with patch("httpx.Client.send") as network:
                run(base)
                network.assert_not_called()
            with self.assertRaises(FileExistsError):
                run(base)
            _, cases = read_suite(base)
            self.assertEqual(sum(map(len, cases.values())), 71)
            for rows in cases.values():
                if len(rows) == 7:
                    self.assertEqual(rows[5]["before"]["history"], 10)
                    self.assertEqual(rows[0]["before"]["history"], 0)
            self.assertEqual(cases["relationship-pair-0"][0]["after"]["relationship"], "dating")
            self.assertEqual(cases["relationship-pair-1"][0]["after"]["relationship"], "friends")
            shutil.copytree(base, other)
            report(base, out, other)
            deck = (out/"blind.md").read_text(encoding="utf8")
            self.assertEqual(deck.count("两者都不合适"), 17)
            self.assertNotIn(base.name, deck)
            self.assertNotIn(other.name, deck)
            keys = json.loads((out/"key.json").read_text())
            self.assertEqual({v["case"] for v in keys.values()}, set(cases))
            for v in keys.values():
                self.assertEqual({v["A"], v["B"]}, {base.name, other.name})
            sample = other/"dating-1.json"
            data = json.loads(sample.read_text(encoding="utf8"))
            data["turns"][0]["message"] = "different"
            sample.write_text(json.dumps(data), encoding="utf8")
            with self.assertRaises(ValueError):
                report(base, Path(tmp)/"bad", other)

    def test_concurrent_poll_sends_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = Mock()
            engine.delivery_lock = threading.RLock()
            engine.delivery_state.return_value = {}
            engine.chat_in_progress.return_value = False
            engine.pending_topics.return_value = ()
            engine.get_settings.return_value = {"proactive_enabled": True}
            engine._get_history.return_value = []
            engine.memory_manager.get_all_memories.return_value = [
                dict(id="t", slot="recent_event", memory="近期事件：昨日参赛",
                     event=dict(status="open", kind="recent_event", revision=0,
                                window=[0, START.timestamp()-1], valid_until=START.timestamp()+86400),
                     recorded_at=(START-timedelta(hours=13)).isoformat())]
            service = ProactiveService(engine, data_dir=tmp)
            barrier = threading.Barrier(2)

            def send(*args, **kwargs):
                try:
                    barrier.wait(timeout=0.3)
                except threading.BrokenBarrierError:
                    pass
                return {"message": "模拟消息"}

            engine.generate_proactive_message.side_effect = send
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: service.poll("user", START), range(2)))
            self.assertEqual(sum(bool(v["message"]) for v in results), 1)
            engine.generate_proactive_message.assert_called_once()
