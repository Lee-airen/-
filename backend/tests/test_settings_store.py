import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from settings_store import DEFAULTS, SettingsStore  # noqa: E402


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-settings-{uuid.uuid4().hex}"
    path.mkdir()
    return path


class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir, True)

    def test_defaults_are_returned_for_new_user(self):
        store = SettingsStore(data_dir=str(self.data_dir))
        self.assertEqual(store.get("u1"), DEFAULTS)

    def test_update_partial_and_persist_across_instances(self):
        store = SettingsStore(data_dir=str(self.data_dir))
        result = store.update("u1", {
            "font_size": "large",
            "send_key": "ctrl_enter",
            "reduced_motion": True,
        })
        self.assertEqual(result["font_size"], "large")
        self.assertEqual(result["send_key"], "ctrl_enter")
        self.assertTrue(result["reduced_motion"])
        self.assertTrue(result["show_message_avatars"])
        self.assertTrue(result["show_avatar_stage"])

        reopened = SettingsStore(data_dir=str(self.data_dir))
        self.assertEqual(reopened.get("u1"), result)

    def test_invalid_key_or_value_is_rejected_without_writing(self):
        store = SettingsStore(data_dir=str(self.data_dir))
        with self.assertRaises(ValueError):
            store.update("u1", {"font_size": "huge"})
        with self.assertRaises(ValueError):
            store.update("u1", {"send_key": "space"})
        with self.assertRaises(ValueError):
            store.update("u1", {"reduced_motion": "yes"})
        with self.assertRaises(ValueError):
            store.update("u1", {"unknown": True})
        self.assertEqual(store.get("u1"), DEFAULTS)
        self.assertFalse((self.data_dir / "settings.json").exists())

    def test_users_are_isolated(self):
        store = SettingsStore(data_dir=str(self.data_dir))
        store.update("u1", {"font_size": "small"})
        self.assertEqual(store.get("u2")["font_size"], "medium")

    def test_corrupt_file_is_backed_up_and_reset(self):
        path = self.data_dir / "settings.json"
        path.write_text("{broken json", encoding="utf-8")
        store = SettingsStore(data_dir=str(self.data_dir))
        self.assertEqual(store.get("u1"), DEFAULTS)
        self.assertTrue(
            any(p.name.startswith("settings.json.broken.") for p in self.data_dir.iterdir())
        )

    def test_partial_or_invalid_stored_values_fall_back(self):
        path = self.data_dir / "settings.json"
        path.write_text(
            '{"version": 1, "users": {"u1": {"font_size": "large", '
            '"send_key": "bogus", "reduced_motion": true, "extra": 1}}}',
            encoding="utf-8",
        )
        store = SettingsStore(data_dir=str(self.data_dir))
        settings = store.get("u1")
        self.assertEqual(settings["font_size"], "large")
        self.assertEqual(settings["send_key"], "enter")
        self.assertTrue(settings["reduced_motion"])
        self.assertNotIn("extra", settings)


if __name__ == "__main__":
    unittest.main()
