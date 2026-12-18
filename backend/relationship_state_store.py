"""
关系进展持久化存储（独立于聊天、摘要、长期记忆与临时边界冷却）。

只保存少量由知夏明确表达触发的关系里程碑：
  secret_crush —— 默认，尚未挑明心意
  dating       —— 已明确表白并互相接受，是恋人
  friends      —— 明确拒绝恋爱、退回朋友或结束恋爱关系

没有好感度分数，也不按聊天轮次自动变化。文件格式：
  backend/data/relationship_state.json
"""

import copy
import json
import os
import threading
import time
from datetime import datetime
from typing import Optional

from persona import SHANGHAI_TZ

DEFAULT_RELATIONSHIP_STATUS = "secret_crush"
RELATIONSHIP_STATUS_LABELS = {
    "secret_crush": "心意藏在心里",
    "dating": "已确认心意",
    "friends": "以朋友相处",
}
RELATIONSHIP_STATUSES = frozenset(RELATIONSHIP_STATUS_LABELS)


def normalize_relationship_status(status: Optional[str]) -> str:
    """未知或损坏的状态安全回退到初始暗恋状态。"""
    return status if status in RELATIONSHIP_STATUSES else DEFAULT_RELATIONSHIP_STATUS


class RelationshipStateStore:
    FILE_NAME = "relationship_state.json"
    STORE_VERSION = 1
    EVIDENCE_MAX_CHARS = 200

    def __init__(self, data_dir: str = None):
        self._data_dir = data_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, self.FILE_NAME)
        self._lock = threading.RLock()
        self._users: dict[str, dict] = {}
        self._load()

    # ---------- 内部持久化 ----------

    def _load(self):
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users", {})
            if isinstance(users, dict):
                for uid, item in users.items():
                    if isinstance(item, dict):
                        self._users[uid] = self._normalize_entry(item)
        except Exception as e:
            print(f"[WARN] 关系进展文件损坏，已备份并回退初始状态: {e}", flush=True)
            try:
                os.replace(self._path, f"{self._path}.broken.{int(time.time())}")
            except Exception:
                pass
            self._users = {}

    def _save(self):
        payload = {"version": self.STORE_VERSION, "users": self._users}
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)

    def _normalize_entry(self, item: dict, now_ts: Optional[float] = None) -> dict:
        stamp = float(now_ts if now_ts is not None else time.time())
        status = normalize_relationship_status(item.get("status"))
        since = item.get("since", stamp)
        updated_at = item.get("updated_at", stamp)
        if not isinstance(since, (int, float)):
            since = stamp
        if not isinstance(updated_at, (int, float)):
            updated_at = stamp
        reason = item.get("reason")
        if not isinstance(reason, str):
            reason = "unspecified"
        evidence = item.get("evidence")
        if not isinstance(evidence, str):
            evidence = ""
        return {
            "status": status,
            "since": float(since),
            "updated_at": float(updated_at),
            "reason": reason[:80],
            "evidence": evidence[:self.EVIDENCE_MAX_CHARS],
        }

    # ---------- 对外 ----------

    def get(self, user_id: str):
        """返回完整记录副本；没有记录时返回 None（不代表默认状态已落盘）。"""
        with self._lock:
            entry = self._users.get(user_id)
            return copy.deepcopy(entry) if entry else None

    def get_status(self, user_id: str) -> str:
        entry = self.get(user_id)
        return entry["status"] if entry else DEFAULT_RELATIONSHIP_STATUS

    def describe(self, user_id: str) -> dict:
        """供管理界面/API 使用的摘要，不泄露本机证据原文。"""
        entry = self.get(user_id)
        status = entry["status"] if entry else DEFAULT_RELATIONSHIP_STATUS
        return {
            "status": status,
            "label": RELATIONSHIP_STATUS_LABELS[status],
            "since": entry["since"] if entry else None,
            "updated_at": entry["updated_at"] if entry else None,
        }

    def set_status(
        self,
        user_id: str,
        status: str,
        reason: str = "explicit_event",
        evidence: str = "",
        now: Optional[datetime] = None,
        since: Optional[float] = None,
    ) -> dict:
        """写入一次明确的关系变化；无效状态会抛出 ValueError，不静默降级。"""
        if status not in RELATIONSHIP_STATUSES:
            raise ValueError(f"未知关系进展状态: {status}")
        stamp = (now or datetime.now(SHANGHAI_TZ)).timestamp()
        entry = {
            "status": status,
            "since": float(since if isinstance(since, (int, float)) else stamp),
            "updated_at": float(stamp),
            "reason": str(reason or "explicit_event")[:80],
            "evidence": str(evidence or "")[:self.EVIDENCE_MAX_CHARS],
        }
        with self._lock:
            self._users[user_id] = entry
            self._save()
            return copy.deepcopy(entry)

    def reset(self, user_id: str, now: Optional[datetime] = None) -> dict:
        """仅由明确的“重置关系进展”入口调用，回到初始暗恋状态。"""
        return self.set_status(
            user_id,
            DEFAULT_RELATIONSHIP_STATUS,
            reason="manual_reset",
            evidence="用户手动重置关系进展",
            now=now,
        )
