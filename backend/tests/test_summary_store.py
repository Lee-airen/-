import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from summary_store import SummaryStore


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-test-{uuid.uuid4().hex}"
    path.mkdir()
    return path


class SummaryStoreTests(unittest.TestCase):
    def setUp(self):
        self.data_dir_path = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir_path, True)
        self.data_dir = str(self.data_dir_path)

    def test_save_get_and_reload(self):
        store = SummaryStore(data_dir=self.data_dir)
        self.assertTrue(store.save("u1", "较早对话摘要", 123.5))
        self.assertFalse(store.save("u1", "", 456.0))

        reopened = SummaryStore(data_dir=self.data_dir)
        info = reopened.get("u1")
        self.assertEqual(info["summary"], "较早对话摘要")
        self.assertEqual(info["covered_ts"], 123.5)

    def test_clear_persists(self):
        store = SummaryStore(data_dir=self.data_dir)
        store.save("u1", "较早对话摘要", 123.5)
        self.assertTrue(store.clear("u1"))
        self.assertFalse(store.clear("u1"))

        reopened = SummaryStore(data_dir=self.data_dir)
        self.assertIsNone(reopened.get("u1"))

    def test_corrupt_file_is_backed_up(self):
        path = self.data_dir_path / SummaryStore.FILE_NAME
        path.write_text("{broken json", encoding="utf-8")
        store = SummaryStore(data_dir=self.data_dir)
        self.assertIsNone(store.get("u1"))
        self.assertTrue(
            any(p.name.startswith("conversation_summaries.json.broken.")
                for p in self.data_dir_path.iterdir())
        )


if __name__ == "__main__":
    unittest.main()
