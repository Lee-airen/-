"""
对话历史持久化存储

与记忆模块严格分离：
  histories.json     —— 原文流水（短期上下文，喂给模型的窗口来源）
  memory_facts.json  —— 提炼后的事实（长期记忆）

写入采用 临时文件 + fsync + os.replace 原子替换，中途崩溃不会写坏原文件。
"""

import json
import os
import threading
import time


class HistoryStore:
    FILE_NAME = "histories.json"

    def __init__(self, data_dir: str = None, max_records: int = 500):
        self._data_dir = data_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, self.FILE_NAME)
        self._max_records = max_records
        self._lock = threading.RLock()
        self._users: dict[str, list[dict]] = {}
        self._deliveries = {}
        self._pauses = {}
        self._load()

    # ---------- 内部 ----------

    def _load(self):
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users", {})
            self._deliveries = data.get("deliveries", {})
            self._pauses = {uid: tuple(topics) for uid, topics in data.get("topic_pauses", {}).items()
                            if isinstance(topics, list) and all(isinstance(t, str) for t in topics)}
            if isinstance(users, dict):
                self._users = {
                    uid: [m for m in items
                          if isinstance(m, dict) and m.get("role") is not None]
                    for uid, items in users.items()
                }
        except Exception as e:
            # 文件损坏：备份后从空开始，不阻断后端启动
            print(f"[WARN] 对话历史文件损坏，已备份并重置: {e}", flush=True)
            try:
                os.replace(self._path, f"{self._path}.broken.{int(time.time())}")
            except Exception:
                pass
            self._users = {}

    def _save(self):
        payload = {"version": 1, "users": self._users, "deliveries": self._deliveries,
                   "topic_pauses": self._pauses}
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)

    # ---------- 对外 ----------

    def load(self, user_id: str) -> list[dict]:
        """返回该用户的完整历史（浅拷贝，调用方改动不影响存储）"""
        with self._lock:
            return [dict(m) for m in self._users.get(user_id, [])]

    def delivery(self, user_id):
        with self._lock:
            return dict(self._deliveries.get(user_id, {}))

    def topic_pauses(self, user_id):
        """None means legacy history without a checkpoint. An empty tuple means resumed."""
        with self._lock:
            return self._pauses.get(user_id)

    def append(self, user_id: str, role: str, content: str, source: str = None, *,
               delivery=None, topic_pauses=None):
        """追加一条消息并落盘；超过上限只淘汰最旧的。返回这条消息的 ts。

        source 可选：如 "fallback" 表示系统兜底模板句（仍保留在历史里供界面/接续使用，
        但构造模型上下文时会被隐藏，避免模型把兜底句当口头禅复读）。
        """
        with self._lock:
            items = self._users.setdefault(user_id, [])
            old_pauses = self._pauses.copy()
            original = list(items)
            ts = time.time()
            # 摘要按时间戳切片；保证同一用户的消息时间戳严格递增。
            if items and ts <= items[-1].get("ts", 0):
                ts = items[-1].get("ts", 0) + 1e-6
            message = {"role": role, "content": content, "ts": ts}
            if source:
                message["source"] = source
            if delivery:
                previous = self.delivery(user_id)
                if previous.get("last_sent_date", "") >= delivery["last_sent_date"]:
                    return None
                message["message_id"] = delivery["message_id"]
                self._deliveries[user_id] = delivery
            if topic_pauses is not None:
                self._pauses[user_id] = tuple(topic_pauses)
            items.append(message)
            if len(items) > self._max_records:
                del items[:len(items) - self._max_records]
            try:
                self._save()
            except OSError:
                self._pauses = old_pauses
                self._users[user_id] = original
                if delivery:
                    self._deliveries[user_id] = previous
                raise
            return ts

    def clear(self, user_id: str, *, topic_pauses=()):
        with self._lock:
            original = self._users.pop(user_id, [])
            old_pauses = self._pauses.copy()
            if topic_pauses:
                self._pauses[user_id] = tuple(topic_pauses)
            else:
                self._pauses.pop(user_id, None)
            try:
                self._save()
            except OSError:
                self._users[user_id] = original
                self._pauses = old_pauses
                raise

    def count(self, user_id: str) -> int:
        with self._lock:
            return len(self._users.get(user_id, []))
