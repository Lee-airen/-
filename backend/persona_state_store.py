"""
小星的临时人际边界冷却状态。

v3 固定人设之后，两人的青梅竹马关系是静态背景，不存在“初识/熟悉/挚友”
晋升、有效轮次或关系重置。本文件只保存一个与用户相关的临时状态：
当出现明确越界时进入短短几轮的克制语气，之后自然恢复。

状态文件：backend/data/persona_state.json
旧版文件中的 relationship_stage / valid_turns / active_dates 会被忽略并在
下次保存时迁移为 version 2；不会写入或改写用户的聊天记录与长期记忆。
"""

import copy
import json
import os
import threading
import time
from datetime import datetime

from persona import SHANGHAI_TZ


class PersonaStateStore:
    FILE_NAME = "persona_state.json"
    STORE_VERSION = 2
    COOLDOWN_TURNS = 3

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
                    if isinstance(item, dict):
                        self._users[uid] = self._normalize_state(item)
                # 旧版状态文件启动后自动落为新结构，旧字段不再保留。
                if self._users and data.get("version") != self.STORE_VERSION:
                    self._save()
        except Exception as e:
            print(f"[WARN] 边界冷却状态文件损坏，已备份并重置: {e}", flush=True)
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

    def _normalize_state(self, state: dict) -> dict:
        try:
            cooldown_turns = max(0, min(self.COOLDOWN_TURNS, int(state.get("cooldown_turns", 0))))
        except (TypeError, ValueError):
            cooldown_turns = 0
        updated_at = state.get("updated_at")
        if not isinstance(updated_at, (int, float)):
            updated_at = time.time()
        return {
            "cooldown_turns": cooldown_turns,
            "updated_at": float(updated_at),
        }

    def _default_state(self, now=None) -> dict:
        stamp = (now or datetime.now(SHANGHAI_TZ)).timestamp()
        return {
            "cooldown_turns": 0,
            "updated_at": float(stamp),
        }

    # ---------- 对外 ----------

    def get(self, user_id: str):
        with self._lock:
            state = self._users.get(user_id)
            return copy.deepcopy(state) if state else None

    def save(self, user_id: str, state: dict):
        with self._lock:
            self._users[user_id] = self._normalize_state(state)
            self._save()
            return copy.deepcopy(self._users[user_id])

    def reset(self, user_id: str, now=None):
        """清空历史或全部记忆时只清除边界冷却；固定关系不由这里管理。"""
        with self._lock:
            self._users[user_id] = self._default_state(now)
            self._save()
            return copy.deepcopy(self._users[user_id])

    def prepare_turn(self, user_id: str, boundary_triggered: bool = False, now=None):
        """
        在生成回复前更新临时边界冷却，返回 (保存后的状态, 本轮是否处于冷却)。

        触发当轮即生效并保留三轮轻冷却；冷却结束后自动恢复原本亲近的语气。
        冷却不是关系降级，更不会把两人变回陌生人。
        """
        with self._lock:
            state = self._normalize_state(
                self._users.get(user_id) or self._default_state(now)
            )
            cooldown_before = int(state.get("cooldown_turns", 0))
            if boundary_triggered:
                state["cooldown_turns"] = self.COOLDOWN_TURNS
                cooling = True
            elif cooldown_before > 0:
                state["cooldown_turns"] = max(cooldown_before - 1, 0)
                cooling = True
            else:
                state["cooldown_turns"] = 0
                cooling = False
            state["updated_at"] = (now or datetime.now(SHANGHAI_TZ)).timestamp()
            self._users[user_id] = self._normalize_state(state)
            self._save()
            return copy.deepcopy(self._users[user_id]), cooling
