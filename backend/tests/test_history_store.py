import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from history_store import HistoryStore


def make_temp_dir():
    """在系统临时目录下建测试目录（不依赖 mkdtemp 的权限继承）。"""
    path = Path(tempfile.gettempdir()) / f"xiaoxing-test-{uuid.uuid4().hex}"
    path.mkdir()
    return path


class HistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.data_dir_path = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir_path, True)
        self.data_dir = str(self.data_dir_path)

    def test_append_and_reload(self):
        store = HistoryStore(data_dir=self.data_dir)
        store.append("u1", "user", "晚上好")
        store.append("u1", "assistant", "晚上好呀")
        reopened = HistoryStore(data_dir=self.data_dir)
        messages = reopened.load("u1")
        self.assertEqual([m["role"] for m in messages], ["user", "assistant"])
        self.assertEqual([m["content"] for m in messages], ["晚上好", "晚上好呀"])

    def test_clear_persists(self):
        store = HistoryStore(data_dir=self.data_dir)
        store.append("u1", "user", "你好")
        store.clear("u1")
        reopened = HistoryStore(data_dir=self.data_dir)
        self.assertEqual(reopened.load("u1"), [])

    def test_max_records_drops_oldest(self):
        store = HistoryStore(data_dir=self.data_dir, max_records=2)
        store.append("u1", "user", "第一条")
        store.append("u1", "assistant", "第二条")
        store.append("u1", "user", "第三条")
        self.assertEqual([m["content"] for m in store.load("u1")], ["第二条", "第三条"])

    def test_source_is_persisted(self):
        store = HistoryStore(data_dir=self.data_dir)
        store.append("u1", "assistant", "知夏，看到你，我忍不住开心起来。", source="fallback")
        store.append("u1", "assistant", "正常的回复。")
        reopened = HistoryStore(data_dir=self.data_dir)
        rows = reopened.load("u1")
        self.assertEqual(rows[0]["source"], "fallback")
        self.assertNotIn("source", rows[1])

    def test_corrupt_file_is_backed_up(self):
        path = self.data_dir_path / HistoryStore.FILE_NAME
        path.write_text("{broken json", encoding="utf-8")
        store = HistoryStore(data_dir=self.data_dir)
        self.assertEqual(store.load("u1"), [])
        self.assertTrue(any(p.name.startswith("histories.json.broken.") for p in self.data_dir_path.iterdir()))


if __name__ == "__main__":
    unittest.main()
