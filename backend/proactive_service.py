"""
小星的主动消息 / 惦记（Proactive Messaging）。

原则：克制、可关闭、不打扰。
- 每天最多 1 条主动消息；安静时段（23:30–07:30）与不合适的时段不发；
- 距最后一条对话至少 4 小时才会日常问候；距最后一条对话至少 1 小时才会跟进旧事；
- 两种触发：
  1) followup：长期记忆里的“约定 / 近期事件”记录满 12 小时、7 天内、最近对话没提过、且没跟进过 → 主动问一句后来怎么样；
  2) daily：每天按 user+日期确定性分到“早上窗口（08:30–10:30）”或“晚上窗口（20:00–22:00）”，到点主动发一条简短问候；
- 由前端轮询 GET /api/proactive/{user_id} 触发：plan → 模型生成 → 作为 assistant 消息写入历史 → 返回给前端展示；
- 状态保存在 data/proactive_state.json（last_sent_date / followed_up）。
"""

import hashlib
import json
import os
import threading
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo
from response_policy import proactive_paused

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

# 允许主动消息的时段：08:00–22:30
ALLOWED_START_HOUR = 8.0
ALLOWED_END_HOUR = 22.5
MORNING_WINDOW = (8.5, 10.5)
EVENING_WINDOW = (20.0, 22.0)
FOLLOWUP_MIN_GAP_SECONDS = 1 * 3600
DAILY_MIN_GAP_SECONDS = 4 * 3600
FOLLOWUP_MIN_AGE_SECONDS = 12 * 3600
FOLLOWUP_MAX_AGE_SECONDS = 7 * 24 * 3600
FOLLOWUP_SLOTS = ("agreement", "recent_event")
_RECENT_HISTORY_MESSAGES = 8


def daily_window_for(user_id: str, date_text: str) -> str:
    """按 user + 日期确定性分到早上或晚上窗口，避免同一天两个时段都发。"""
    seed = int(hashlib.sha256(f"{user_id}:{date_text}".encode("utf-8")).hexdigest(), 16)
    return "morning" if seed % 2 == 0 else "evening"


class ProactiveService:
    FILE_NAME = "proactive_state.json"

    def __init__(self, engine, data_dir: Optional[str] = None):
        self.engine = engine
        base_dir = data_dir or getattr(engine, "_data_dir", None) or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(base_dir, exist_ok=True)
        self._path = os.path.join(base_dir, self.FILE_NAME)
        self._lock = threading.RLock()
        self._users: dict = {}
        self._load()

    # ---------- 状态存储 ----------

    def _load(self):
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users") if isinstance(data, dict) else None
            if isinstance(users, dict):
                self._users = users
        except Exception as e:
            print(f"[WARN] 主动消息状态文件损坏，已忽略并重置: {e}", flush=True)
            self._users = {}

    def _save(self):
        payload = {"version": 1, "users": self._users}
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)

    def _user_state(self, user_id: str) -> dict:
        state = self._users.get(user_id)
        return dict(state) if isinstance(state, dict) else {}

    # ---------- 规划 ----------

    @staticmethod
    def _resolve_now(now: Optional[datetime]) -> datetime:
        current = now or datetime.now(SHANGHAI_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=SHANGHAI_TZ)
        return current.astimezone(SHANGHAI_TZ)

    def _enabled(self, user_id: str) -> bool:
        try:
            settings = self.engine.get_settings(user_id) or {}
        except Exception:
            settings = {}
        return bool(settings.get("proactive_enabled", True))

    def _last_message_ts(self, history) -> Optional[float]:
        timestamps = [
            float(m.get("ts")) for m in (history or [])
            if isinstance(m, dict) and isinstance(m.get("ts"), (int, float))
        ]
        return max(timestamps) if timestamps else None

    def _pick_followup(self, user_id: str, history, state: dict, now_ts: float):
        memory_manager = getattr(self.engine, "memory_manager", None)
        if not memory_manager:
            return None
        followed = set(state.get("followed_up") or [])
        recent_text = "\n".join(
            str(m.get("content") or "") for m in (history or [])[-_RECENT_HISTORY_MESSAGES:]
            if isinstance(m, dict)
        )
        candidates = []
        try:
            memories = memory_manager.get_all_memories(user_id)
        except Exception:
            return None
        for item in memories:
            if not isinstance(item, dict) or item.get("slot") not in FOLLOWUP_SLOTS:
                continue
            if item.get("id") in followed:
                continue
            memory = str(item.get("memory") or "")
            value = memory.split("：", 1)[-1].strip() if "：" in memory else memory.strip()
            if not value or value in recent_text:
                continue
            recorded_at = str(item.get("recorded_at") or "")
            try:
                recorded_ts = datetime.fromisoformat(recorded_at).timestamp()
            except (ValueError, TypeError):
                continue
            age = now_ts - recorded_ts
            if age < FOLLOWUP_MIN_AGE_SECONDS or age > FOLLOWUP_MAX_AGE_SECONDS:
                continue
            candidates.append((recorded_ts, item))
        if not candidates:
            return None
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        return candidates[0][1]

    def plan(self, user_id: str, now: Optional[datetime] = None) -> Optional[dict]:
        """决定此刻是否该主动开口；返回 {kind, ...} 或 None。"""
        if not self._enabled(user_id):
            return None
        now_dt = self._resolve_now(now)
        hour = now_dt.hour + now_dt.minute / 60.0 + now_dt.second / 3600.0
        if not (ALLOWED_START_HOUR <= hour < ALLOWED_END_HOUR):
            return None
        today = now_dt.date().isoformat()
        state = self._user_state(user_id)
        if state.get("last_sent_date") == today:
            return None

        history = self.engine._get_history(user_id) or []
        if proactive_paused(history):
            return None
        last_ts = self._last_message_ts(history)
        gap = (now_dt.timestamp() - last_ts) if last_ts is not None else float("inf")

        if gap >= FOLLOWUP_MIN_GAP_SECONDS:
            fact = self._pick_followup(user_id, history, state, now_dt.timestamp())
            if fact and not proactive_paused(history, fact.get("memory", "")):
                return {
                    "kind": "followup",
                    "fact_id": fact.get("id"),
                    "memory": fact.get("memory") or "",
                }

        if gap >= DAILY_MIN_GAP_SECONDS:
            window = daily_window_for(user_id, today)
            start, end = MORNING_WINDOW if window == "morning" else EVENING_WINDOW
            if start <= hour < end:
                return {"kind": "daily", "window": window}
        return None

    # ---------- 触发 ----------

    def poll(self, user_id: str, now: Optional[datetime] = None) -> dict:
        """前端轮询入口：该发时生成一条主动消息并落盘历史，返回 {message, reason, emotion}。"""
        plan = self.plan(user_id, now)
        if not plan:
            return {"message": None, "reason": None, "emotion": self.engine.get_emotion(user_id)}
        result = self.engine.generate_proactive_message(
            user_id,
            plan["kind"],
            detail=plan.get("memory", ""),
            window=plan.get("window", ""),
        )
        message = str((result or {}).get("message") or "").strip()
        if not message:
            return {"message": None, "reason": None, "emotion": self.engine.get_emotion(user_id)}

        now_dt = self._resolve_now(now)
        with self._lock:
            state = self._user_state(user_id)
            state["last_sent_date"] = now_dt.date().isoformat()
            state["last_sent_ts"] = now_dt.timestamp()
            if plan["kind"] == "followup" and plan.get("fact_id"):
                followed = list(state.get("followed_up") or [])
                followed.append(plan["fact_id"])
                state["followed_up"] = followed[-50:]
            self._users[user_id] = state
            self._save()

        return {
            "message": message,
            "reason": plan["kind"],
            "emotion": (result or {}).get("emotion") or self.engine.get_emotion(user_id),
        }
