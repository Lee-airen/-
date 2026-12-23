"""
用户界面设置持久化存储

保存非敏感的桌面端偏好，API Key 等敏感配置仍留在 .env。
数据文件：data/settings.json
"""

import copy
import json
import os
import threading
import time


DEFAULTS = {
    "font_size": "medium",
    "reduced_motion": False,
    "show_message_avatars": True,
    "send_key": "enter",
    "show_avatar_stage": True,
    "proactive_enabled": True,
}

_ENUM_VALUES = {
    "font_size": {"small", "medium", "large"},
    "send_key": {"enter", "ctrl_enter"},
}
_BOOLEAN_KEYS = {
    "reduced_motion",
    "show_message_avatars",
    "show_avatar_stage",
    "proactive_enabled",
}


def _coerce_settings(raw) -> dict:
    """读取旧数据时逐项容错，单项异常回退默认值。"""
    result = copy.deepcopy(DEFAULTS)
    if not isinstance(raw, dict):
        return result
    for key in DEFAULTS:
        if key not in raw:
            continue
        value = raw[key]
        if key in _ENUM_VALUES:
            if isinstance(value, str) and value in _ENUM_VALUES[key]:
                result[key] = value
        elif isinstance(value, bool):
            result[key] = value
    return result


def _validate_patch(patch) -> dict:
    if not isinstance(patch, dict):
        raise ValueError("设置格式必须为对象")
    cleaned = {}
    for key, value in patch.items():
        if key not in DEFAULTS:
            raise ValueError(f"未知设置项：{key}")
        if key in _ENUM_VALUES:
            if not isinstance(value, str) or value not in _ENUM_VALUES[key]:
                raise ValueError(f"{key} 的取值无效")
        elif key in _BOOLEAN_KEYS:
            if not isinstance(value, bool):
                raise ValueError(f"{key} 必须是布尔值")
        cleaned[key] = value
    return cleaned


class SettingsStore:
    FILE_NAME = "settings.json"

    def __init__(self, data_dir: str = None):
        self._data_dir = data_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, self.FILE_NAME)
        self._lock = threading.RLock()
        self._users: dict[str, dict] = {}
        self._load()

    # ---------- 持久化 ----------

    def _load(self):
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            users = data.get("users", {})
            if isinstance(users, dict):
                self._users = {
                    uid: _coerce_settings(item)
                    for uid, item in users.items()
                    if isinstance(uid, str)
                }
        except Exception as e:
            print(f"[WARN] 设置文件损坏，已备份并重置: {e}", flush=True)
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

    def get(self, user_id: str) -> dict:
        with self._lock:
            return copy.deepcopy(self._users.get(user_id, DEFAULTS))

    def update(self, user_id: str, patch: dict) -> dict:
        cleaned = _validate_patch(patch)
        with self._lock:
            state = copy.deepcopy(self._users.get(user_id, DEFAULTS))
            state.update(cleaned)
            self._users[user_id] = state
            self._save()
            return copy.deepcopy(state)
