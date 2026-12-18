import json
import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from persona import SHANGHAI_TZ  # noqa: E402
from persona_state_store import PersonaStateStore  # noqa: E402


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-persona-{uuid.uuid4().hex}"
    path.mkdir()
    return path


def at(hour=21):
    return datetime(2026, 12, 18, hour, 0, tzinfo=SHANGHAI_TZ)


class PersonaStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir, True)
        self.store = PersonaStateStore(data_dir=str(self.data_dir))

    def test_new_user_has_only_default_cooldown_state(self):
        self.assertIsNone(self.store.get("new"))
        state, cooling = self.store.prepare_turn("new", boundary_triggered=False, now=at())
        self.assertFalse(cooling)
        self.assertEqual(state["cooldown_turns"], 0)
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})
        self.assertNotIn("relationship_stage", state)
        self.assertNotIn("valid_turns", state)
        self.assertNotIn("active_dates", state)

    def test_boundary_cooldown_lasts_four_visible_turns_then_recovers(self):
        state, cooling = self.store.prepare_turn("u1", boundary_triggered=True, now=at())
        self.assertTrue(cooling)
        self.assertEqual(state["cooldown_turns"], 3)

        # 触发当轮 + 后续三轮都保持冷却；冷却递减与旧版兼容。
        for expected in (2, 1, 0):
            state, cooling = self.store.prepare_turn("u1", boundary_triggered=False, now=at())
            self.assertTrue(cooling)
            self.assertEqual(state["cooldown_turns"], expected)

        state, cooling = self.store.prepare_turn("u1", boundary_triggered=False, now=at())
        self.assertFalse(cooling)
        self.assertEqual(state["cooldown_turns"], 0)

    def test_cooldown_survives_restart(self):
        self.store.prepare_turn("u1", boundary_triggered=True, now=at())
        reopened = PersonaStateStore(data_dir=str(self.data_dir))
        self.assertEqual(reopened.get("u1")["cooldown_turns"], 3)
        state, cooling = reopened.prepare_turn("u1", now=at())
        self.assertTrue(cooling)
        self.assertEqual(state["cooldown_turns"], 2)

    def test_reset_only_clears_cooldown(self):
        self.store.prepare_turn("u1", boundary_triggered=True, now=at())
        state = self.store.reset("u1")
        self.assertEqual(state["cooldown_turns"], 0)
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})
        # 不保存任何可被误解为关系阶段或关系分数的字段。
        for obsolete in (
            "relationship_stage", "valid_turns", "active_dates", "last_active_at",
        ):
            self.assertNotIn(obsolete, state)

    def test_legacy_progress_file_is_migrated_to_cooldown_only(self):
        legacy_path = self.data_dir / "persona_state.json"
        legacy_path.write_text(json.dumps({
            "version": 1,
            "users": {
                "u1": {
                    "relationship_stage": "close_friend",
                    "valid_turns": 120,
                    "active_dates": ["2026-12-08", "2026-12-18"],
                    "cooldown_turns": 2,
                    "last_active_at": 100.0,
                    "updated_at": 100.0,
                },
            },
        }, ensure_ascii=False), encoding="utf-8")
        store = PersonaStateStore(data_dir=str(self.data_dir))
        state = store.get("u1")
        self.assertEqual(state["cooldown_turns"], 2)
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})

        saved = json.loads(legacy_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], PersonaStateStore.STORE_VERSION)
        self.assertEqual(set(saved["users"]["u1"]), {"cooldown_turns", "updated_at"})
        self.assertNotIn("relationship_stage", saved["users"]["u1"])
        self.assertNotIn("valid_turns", saved["users"]["u1"])

    def test_invalid_cooldown_values_are_clamped(self):
        self.assertEqual(self.store.save("u1", {"cooldown_turns": 999})["cooldown_turns"], 3)
        self.assertEqual(self.store.save("u1", {"cooldown_turns": -8})["cooldown_turns"], 0)
        self.assertEqual(self.store.save("u1", {"cooldown_turns": "bad"})["cooldown_turns"], 0)

    def test_corrupt_file_is_backed_up_and_rebuilt(self):
        path = self.data_dir / "persona_state.json"
        path.write_text("{not-json", encoding="utf-8")
        store = PersonaStateStore(data_dir=str(self.data_dir))
        self.assertIsNone(store.get("u1"))
        backups = list(self.data_dir.glob("persona_state.json.broken.*"))
        self.assertTrue(backups)
        state, cooling = store.prepare_turn("u1", now=at())
        self.assertFalse(cooling)
        self.assertEqual(state["cooldown_turns"], 0)


if __name__ == "__main__":
    unittest.main()
