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
from relationship_state_store import (  # noqa: E402
    DEFAULT_RELATIONSHIP_STATUS,
    RELATIONSHIP_STATUS_LABELS,
    RELATIONSHIP_STATUSES,
    RelationshipStateStore,
)


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-relationship-{uuid.uuid4().hex}"
    path.mkdir()
    return path


def at():
    return datetime(2026, 12, 18, 22, 0, tzinfo=SHANGHAI_TZ)


class RelationshipStateStoreTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir, True)
        self.store = RelationshipStateStore(data_dir=str(self.data_dir))

    def test_absent_state_defaults_to_secret_crush_without_creating_file(self):
        self.assertEqual(DEFAULT_RELATIONSHIP_STATUS, "secret_crush")
        self.assertEqual(self.store.get_status("new"), "secret_crush")
        self.assertIsNone(self.store.get("new"))
        self.assertEqual(
            self.store.describe("new"),
            {
                "status": "secret_crush",
                "label": "心意藏在心里",
                "since": None,
                "updated_at": None,
            },
        )
        self.assertFalse((self.data_dir / "relationship_state.json").exists())
        self.assertEqual(
            set(RELATIONSHIP_STATUS_LABELS),
            {"secret_crush", "dating", "friends"},
        )
        self.assertEqual(RELATIONSHIP_STATUSES, frozenset(RELATIONSHIP_STATUS_LABELS))

    def test_set_status_persists_across_instances_and_all_fields(self):
        evidence = "小星姐，我喜欢你，我想和你在一起。" * 20
        saved = self.store.set_status(
            "u1", "dating", reason="explicit_confession", evidence=evidence, now=at()
        )
        self.assertEqual(saved["status"], "dating")
        self.assertEqual(saved["reason"], "explicit_confession")
        self.assertEqual(saved["since"], at().timestamp())
        self.assertEqual(saved["updated_at"], at().timestamp())
        self.assertEqual(len(saved["evidence"]), RelationshipStateStore.EVIDENCE_MAX_CHARS)

        reopened = RelationshipStateStore(data_dir=str(self.data_dir))
        loaded = reopened.get("u1")
        self.assertEqual(loaded["status"], "dating")
        self.assertEqual(loaded["evidence"], saved["evidence"])
        description = reopened.describe("u1")
        self.assertEqual(description["label"], "已确认心意")
        self.assertNotIn("evidence", description)
        raw = json.loads((self.data_dir / "relationship_state.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(raw["users"]["u1"]["status"], "dating")

    def test_each_transition_and_per_user_isolation(self):
        for status in ("friends", "dating", "secret_crush"):
            with self.subTest(status=status):
                self.store.set_status("u1", status, reason="test", now=at())
                self.assertEqual(self.store.get_status("u1"), status)
                self.assertEqual(self.store.get_status("u2"), "secret_crush")

    def test_invalid_status_raises_without_corrupting_current_status(self):
        self.store.set_status("u1", "dating", now=at())
        with self.assertRaises(ValueError):
            self.store.set_status("u1", "affection_999", now=at())
        self.assertEqual(self.store.get_status("u1"), "dating")

    def test_manual_reset_returns_to_default_and_keeps_audit_reason(self):
        self.store.set_status("u1", "dating", now=at())
        reset = self.store.reset("u1", now=at())
        self.assertEqual(reset["status"], "secret_crush")
        self.assertEqual(reset["reason"], "manual_reset")
        reopened = RelationshipStateStore(data_dir=str(self.data_dir))
        self.assertEqual(reopened.get_status("u1"), "secret_crush")

    def test_unknown_stored_status_falls_back_to_safe_default(self):
        (self.data_dir / "relationship_state.json").write_text(json.dumps({
            "version": 1,
            "users": {"u1": {"status": "future_status", "reason": "test"}},
        }), encoding="utf-8")
        store = RelationshipStateStore(data_dir=str(self.data_dir))
        self.assertEqual(store.get_status("u1"), "secret_crush")

    def test_corrupt_file_is_backed_up_and_defaults(self):
        path = self.data_dir / "relationship_state.json"
        path.write_text("{broken json", encoding="utf-8")
        store = RelationshipStateStore(data_dir=str(self.data_dir))
        self.assertEqual(store.get_status("u1"), "secret_crush")
        backups = list(self.data_dir.glob("relationship_state.json.broken.*"))
        self.assertTrue(backups)


if __name__ == "__main__":
    unittest.main()
