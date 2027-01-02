"""
小星的主动消息 / 惦记（Proactive Messaging）。

原则：克制、可关闭、不打扰。
- 每天最多 1 条主动消息，仅 08:00 至 22:30 前允许；
- 距最后一条对话至少 4 小时才会日常问候；距最后一条对话至少 1 小时才会跟进旧事；
- 两种触发：
  1) followup：明确日期窗口结束后，仍有效、未关闭、未跟进的安排才可考虑；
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
        self._inflight = set()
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
        state = dict(state) if isinstance(state, dict) else {}
        saved = self.engine.delivery_state(user_id)
        if saved.get("last_sent_ts", 0) > state.get("last_sent_ts", 0):
            return saved
        return state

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
            return False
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
            event = item.get("event") or {}
            window = event.get("window")
            if (not window or event.get("status") != "open" or event.get("kind") == "waiting"
                    or not window[1] <= now_ts < event["valid_until"]):
                continue
            revision = event["revision"]
            marker = item.get("id") if not revision else f"{item['id']}:{revision}"
            if marker in followed:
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
        if self.engine.chat_in_progress(user_id) or not self._enabled(user_id):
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
        pending = self.engine.pending_topics(user_id)
        if proactive_paused(history, pending=pending):
            return None
        last_ts = self._last_message_ts(history)
        gap = (now_dt.timestamp() - last_ts) if last_ts is not None else float("inf")

        if gap >= FOLLOWUP_MIN_GAP_SECONDS:
            fact = self._pick_followup(user_id, history, state, now_dt.timestamp())
            if fact and not proactive_paused(history, fact.get("memory", ""), pending=pending):
                return {
                    "kind": "followup",
                    "fact_id": fact.get("id"),
                    "revision": fact["event"]["revision"],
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
        """Reserve per user. No locks are held across generation."""
        def silent():
            return {"message": None, "reason": None, "emotion": self.engine.get_emotion(user_id)}

        with self._lock:
            if user_id in self._inflight:
                return silent()
            self._inflight.add(user_id)
        try:
            started = self._resolve_now(now)
            token = self.engine.delivery_token(user_id)
            plan = self.plan(user_id, started)
            if not plan:
                return silent()
            day = started.date().isoformat()
            try:
                result = self.engine.generate_proactive_message(
                    user_id, plan["kind"], detail=plan.get("memory", ""),
                    window=plan.get("window", ""), now=started, commit=False,
                )
            except Exception as exc:
                print(f"[WARN] 主动消息草稿失败: {type(exc).__name__}", flush=True)
                return silent()
            message = str((result or {}).get("message") or "").strip()
            if not message:
                return silent()
            with self.engine.delivery_lock:
                current = self._resolve_now(now)
                if (current.date().isoformat() != day or self.engine.delivery_token(user_id) != token
                        or self.plan(user_id, current) != plan
                        or proactive_paused(self.engine._get_history(user_id), message,
                                            pending=self.engine.pending_topics(user_id))):
                    return silent()
                stamp = current.timestamp()
                mid = hashlib.sha256(f"proactive:{user_id}:{day}".encode()).hexdigest()[:24]
                state = self._user_state(user_id)
                state.update(message_id=mid, last_sent_date=day, last_sent_ts=stamp)
                source = plan.get("fact_id")
                if source:
                    revision = plan["revision"]
                    marker = source if not revision else f"{source}:{revision}"
                    state["followed_up"] = (state.get("followed_up", []) + [marker])[-50:]
                # The history row and delivery receipt share one atomic file replace.
                try:
                    if not self.engine._commit_assistant_history(
                            user_id, message, source="proactive", delivery=state):
                        return silent()
                except OSError:
                    return silent()
                self._users[user_id] = state
                try:
                    if source:
                        self.engine.memory_manager.mark_followed(user_id, source, revision, stamp)
                    self._save()
                except OSError:
                    print("[WARN] 主动记录缓存写入失败，以历史回执为准", flush=True)
                return {"message": message, "reason": plan["kind"], "message_id": mid,
                        "emotion": result.get("emotion") or self.engine.get_emotion(user_id)}
        finally:
            with self._lock:
                self._inflight.discard(user_id)
