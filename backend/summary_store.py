"""
较早对话摘要持久化存储

与历史原文、结构化长期记忆分开保存：
  histories.json               —— 最近对话原文
  conversation_summaries.json  —— 较早对话的滚动摘要
  memory_facts.json            —— 提炼后的长期事实

每个用户记录一份摘要和它覆盖到的最后一条消息时间戳。
"""

import json
import os
import threading
import time


class SummaryStore:
    FILE_NAME = "conversation_summaries.json"

    def __init__(self, data_dir: str = None):
        self._data_dir = data_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, self.FILE_NAME)
        self._lock = threading.RLock()
        self._users: dict[str, dict] = {}
        self._load()

    # ---------- 内部 ----------

    def _load(self):
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users", {})
            if isinstance(users, dict):
                for uid, item in users.items():
                    if not isinstance(item, dict):
                        continue
                    summary = item.get("summary")
                    covered_ts = item.get("covered_ts")
                    if not isinstance(summary, str) or not summary.strip():
                        continue
                    if not isinstance(covered_ts, (int, float)):
                        continue
                    self._users[uid] = {
                        "summary": summary.strip(),
                        "covered_ts": float(covered_ts),
                        "updated_at": item.get("updated_at", time.time()),
                    }
        except Exception as e:
            # 文件损坏：备份后从空开始，不阻断启动
            print(f"[WARN] 对话摘要文件损坏，已备份并重置: {e}", flush=True)
            try:
                os.replace(self._path, f"{self._path}.broken.{int(time.time())}")
            except Exception:
                pass
            self._users = {}

    def _save(self):
        payload = {"version": 1, "users": self._users}
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)

    # ---------- 对外 ----------

    def get(self, user_id: str):
        """返回该用户的摘要信息；没有时返回 None。"""
        with self._lock:
            item = self._users.get(user_id)
            return dict(item) if item else None

    def save(self, user_id: str, summary: str, covered_ts: float) -> bool:
        """写入/覆盖滚动摘要，covered_ts 是摘要已经覆盖到的消息时间戳。"""
        summary = (summary or "").strip()
        if not summary or not isinstance(covered_ts, (int, float)):
            return False
        with self._lock:
            self._users[user_id] = {
                "summary": summary,
                "covered_ts": float(covered_ts),
                "updated_at": time.time(),
            }
            self._save()
            return True

    def clear(self, user_id: str) -> bool:
        """清空某个用户的摘要；没有时返回 False。"""
        with self._lock:
            if user_id not in self._users:
                return False
            self._users.pop(user_id, None)
            self._save()
            return True
