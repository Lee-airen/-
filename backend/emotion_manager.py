"""
小星情绪系统 v1

- 用户当前情绪：按本轮消息用保守规则判断，不写入长期记忆。
- 小星心情：持久化到 emotion_state.json，带强度并按半衰期惰性衰减。
- 不额外调用模型；只影响提示词语气和前端心情徽章。
"""

import copy
import json
import os
import re
import threading
import time
from datetime import datetime
from typing import Optional


EMOTION_CONFIG = {
    "mood": "calm",
    "intensity": 0.0,
    "half_life_hours": 3.5,
    "reset_threshold": 0.15,
    "step_delta": 0.15,
    "max_intensity": 0.80,
    "oppose_decay": 0.25,
    "confidence_min": 0.60,
    "tired_after_hour": 23.5,
    "tired_min_turns": 8,
    "tired_max_intensity": 0.50,
}

MOOD_LABELS = {
    "calm": "平静",
    "happy": "开心",
    "gentle": "温柔",
    "playful": "俏皮",
    "shy": "害羞",
    "worried": "担心",
    "tired": "疲惫",
    "upset": "生气",
}

USER_EMOTION_LABELS = {
    "neutral": "中性",
    "happy": "开心",
    "affectionate": "亲昵",
    "sad": "难过",
    "anxious": "焦虑",
    "angry": "生气",
    "tired": "疲惫",
}

_MOOD_GROUPS = {
    "happy": "positive",
    "gentle": "positive",
    "playful": "positive",
    "shy": "positive",
    "worried": "negative",
    "tired": "negative",
    "upset": "negative",
}

_SIGNAL_TO_MOOD = {
    "affection": "shy",
    "praise": "happy",
    "happy": "happy",
    "humor": "playful",
    "distress": "worried",
    "anger": "calm",
    "tired": "gentle",
}

_SIGNAL_PRIORITY = {
    "distress": 0,
    "anger": 1,
    "tired": 2,
    "affection": 3,
    "praise": 4,
    "happy": 5,
    "humor": 6,
}

_FIRST_PERSON = {"我", "我们", "咱们", "自己", "本人"}
_SECOND_PERSON = {"你", "您", "小星"}
_SUBJECT_TOKENS = (
    "我们", "咱们", "自己", "本人", "朋友", "同事", "同学", "家人",
    "妈妈", "爸爸", "老师", "老板", "孩子", "宠物", "别人", "有人",
    "大家", "他们", "她们", "它们", "你们", "我妈", "我爸", "我家",
    "家里", "女朋友", "男朋友", "小星",
    "我", "你", "您", "他", "她", "它", "猫", "狗",
)
_SUBJECT_RE = re.compile(
    "|".join(re.escape(token) for token in sorted(_SUBJECT_TOKENS, key=len, reverse=True))
)

_CLAUSE_SPLIT_RE = re.compile(r"[，,。.!！；;\n]+|但是|可是|不过|然而|而且|并且")
_QUESTION_RE = re.compile(r"[?？]|(?:吗|呢|么|吧)\s*$|是不是|会不会|难道|为什么")
_UNCERTAIN_RE = re.compile(r"可能|也许|大概|好像|似乎|听说|不确定|估计|应该|或许")
_NEGATION_RE = re.compile(r"[不没别未无]")
_NON_NEGATION_WORDS = ("特别", "无比", "别人", "分别", "区别", "未来", "告别", "不错")

# (signal, 用户情绪标签, 基础置信度, 是否允许第二人称主语, 模式列表)
_SIGNAL_RULES = (
    (
        "affection",
        "affectionate",
        0.85,
        False,
        ("喜欢你", "爱你", "想你", "抱抱", "亲亲", "贴贴", "么么", "陪我"),
    ),
    (
        "praise",
        "happy",
        0.75,
        True,
        ("谢谢", "感谢", "谢啦", "辛苦", "真好", "真棒", "好棒",
         "厉害", "可爱", "太棒了", "不错"),
    ),
    (
        "happy",
        "happy",
        0.80,
        False,
        ("开心", "高兴", "好耶", "太好了", "美滋滋"),
    ),
    (
        "humor",
        "happy",
        0.70,
        True,
        ("哈哈+", "嘿嘿+", "笑死", "好笑", "搞笑", "乐死", "逗死", "好逗"),
    ),
    (
        "distress",
        "sad",
        0.85,
        False,
        ("不开心", "不高兴", "不快乐", "难过", "伤心", "想哭", "哭了",
         "委屈", "失落", "心痛", "很丧", "心情不好", "郁闷"),
    ),
    (
        "distress",
        "anxious",
        0.82,
        False,
        ("焦虑", "紧张", "害怕", "好慌", "压力好大", "睡不着",
         "不安", "担心", "慌张"),
    ),
    (
        "anger",
        "angry",
        0.82,
        False,
        ("生气", "气死", "愤怒", "火大", "恼火", "烦死", "好烦",
         "烦人", "烦躁", "心烦", "你气死我", "你烦死我"),
    ),
    (
        "tired",
        "tired",
        0.80,
        False,
        ("好累", "很累", "太累", "累了", "累死", "疲惫", "困了",
         "好困", "太困", "没力气", "乏了", "没睡好", "想睡", "我累"),
    ),
)

# 小星自己的价值底线：只有明确、正面地把艺术贬成赚钱/权力工具或垃圾时才触发。
# 普通的不同审美、对某幅作品的批评、疑问句和否定句（“艺术不只是为了赚钱”）都不算。
_ART_DISRESPECT_RE = re.compile(
    r"(?:艺术|画画|绘画|创作)(?:这东西|这玩意|这行|这些)?"
    r"(?:不过|就|只是|只|无非|完全|根本)?(?:算是|是)?(?:用来)?"
    r"(?:(?:赚钱|捞钱|挣钱)(?:的工具|工具|的手段|的)?|变现工具|换钱的工具|流量密码|讨好别人的工具|"
    r"伺候金钱的工具|权力的附庸|金钱的附庸|垃圾|狗屁|没用|一文不值|不值得尊重)"
    r"|(?:艺术|画画|绘画|创作)(?:只|就|不过|无非)?(?:是)?为了?"
    r"(?:赚钱|挣钱|捞钱|挣大钱|名利|讨好|升官|权力|金钱|钱)"
    r"|(?:艺术|画画|绘画)(?:全|都)?(?:是|算)(?:垃圾|狗屁|骗人的|没用的东西)"
    r"|(?:有钱|金钱|权力)(?:才|就)?(?:有|是|能代表)(?:真正的)?艺术"
)
_NEGATED_ART_VIEW_RE = re.compile(
    r"(?:不认为|不觉得|不同意|反对|反驳|并不认为|并非|不是|不该|不应该|不能把|别把|不要把|难道).{0,10}$"
)


def detect_art_disrespect(text: str) -> bool:
    """保守判断本轮是否有人明确亵渎/贬低艺术；疑问句与否定表达不触发。"""
    raw = text or ""
    for match in _ART_DISRESPECT_RE.finditer(raw):
        prefix = raw[max(0, match.start() - 14):match.start()]
        if _NEGATED_ART_VIEW_RE.search(prefix):
            continue
        tail = raw[match.end():match.end() + 16]
        if re.search(r"^[^。！？\n]{0,14}[?？]", tail):
            continue
        if re.search(r"^[^。！？\n]{0,14}(?:吗|呢|么)(?=[。！!，,\s]|$)", tail):
            continue
        return True
    return False


def _last_subject(prefix: str) -> Optional[str]:
    matches = list(_SUBJECT_RE.finditer(prefix or ""))
    return matches[-1].group(0) if matches else None


def _has_negation(prefix: str) -> bool:
    window = (prefix or "")[-6:]
    for word in _NON_NEGATION_WORDS:
        window = window.replace(word, "")
    return bool(_NEGATION_RE.search(window))


def detect_user_emotion(text: str) -> dict:
    """
    保守识别用户本轮情绪。

    返回 label / confidence / signal；无明确信号时返回 neutral。
    不做额外模型调用，否定、疑问、不确定和对第三方的描述默认识别失败。
    """
    best = None
    for raw_clause in _CLAUSE_SPLIT_RE.split(text or ""):
        clause = (raw_clause or "").strip()
        if not clause:
            continue
        if _QUESTION_RE.search(clause):
            continue
        if _UNCERTAIN_RE.search(clause):
            continue

        for signal, label, base_confidence, allow_second, patterns in _SIGNAL_RULES:
            for pattern in patterns:
                for match in re.finditer(pattern, clause):
                    prefix = clause[:match.start()]
                    if _has_negation(prefix):
                        continue

                    subject = _last_subject(prefix)
                    if subject in _FIRST_PERSON:
                        confidence = base_confidence
                    elif subject is None:
                        confidence = max(0.0, base_confidence - 0.05)
                    elif subject in _SECOND_PERSON:
                        if not allow_second:
                            continue
                        confidence = max(0.0, base_confidence - 0.05)
                    else:
                        continue

                    candidate = {
                        "label": label,
                        "confidence": round(confidence, 2),
                        "signal": signal,
                    }
                    if best is None:
                        best = candidate
                        continue
                    better = (
                        candidate["confidence"] > best["confidence"]
                        or (
                            candidate["confidence"] == best["confidence"]
                            and _SIGNAL_PRIORITY[signal] < _SIGNAL_PRIORITY[best["signal"]]
                        )
                    )
                    if better:
                        best = candidate

    if best is None:
        return {"label": "neutral", "confidence": 0.0, "signal": None}
    return best


class EmotionManager:
    FILE_NAME = "emotion_state.json"

    def __init__(self, data_dir: str = None):
        self._data_dir = data_dir or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "data"
        )
        os.makedirs(self._data_dir, exist_ok=True)
        self._path = os.path.join(self._data_dir, self.FILE_NAME)
        self._lock = threading.RLock()
        self._users: dict[str, dict] = {}
        self._last_turns: dict[str, dict] = {}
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
                for uid, item in users.items():
                    if not isinstance(uid, str):
                        continue
                    state = self._normalize_state(item)
                    if state is not None:
                        self._users[uid] = state
        except Exception as e:
            print(f"[WARN] 情绪状态文件损坏，已备份并重置: {e}", flush=True)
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

    def _normalize_state(self, item) -> Optional[dict]:
        if not isinstance(item, dict):
            return None
        mood = item.get("mood", EMOTION_CONFIG["mood"])
        if mood not in MOOD_LABELS:
            mood = "calm"
        try:
            intensity = float(item.get("intensity", 0.0))
        except (TypeError, ValueError):
            intensity = 0.0
        intensity = max(0.0, min(EMOTION_CONFIG["max_intensity"], intensity))
        if mood == "calm" or intensity < EMOTION_CONFIG["reset_threshold"]:
            mood = "calm"
            intensity = 0.0
        updated_at = item.get("updated_at")
        if not isinstance(updated_at, (int, float)):
            updated_at = time.time()
        return {
            "mood": mood,
            "intensity": intensity,
            "updated_at": float(updated_at),
        }

    # ---------- 状态计算 ----------

    def _default_state(self, now_ts: float) -> dict:
        return {
            "mood": EMOTION_CONFIG["mood"],
            "intensity": float(EMOTION_CONFIG["intensity"]),
            "updated_at": float(now_ts),
        }

    def _decayed(self, state: Optional[dict], now_ts: float) -> dict:
        if not state:
            return self._default_state(now_ts)
        mood = state.get("mood", "calm")
        intensity = float(state.get("intensity", 0.0))
        if mood == "calm" or intensity <= 0:
            return {
                "mood": "calm",
                "intensity": 0.0,
                "updated_at": state.get("updated_at", now_ts),
            }

        elapsed = max(0.0, now_ts - float(state.get("updated_at", now_ts)))
        half_life = float(EMOTION_CONFIG["half_life_hours"])
        if half_life > 0 and elapsed > 0:
            intensity *= 2 ** (-elapsed / 3600.0 / half_life)
        intensity = max(0.0, min(EMOTION_CONFIG["max_intensity"], intensity))
        if intensity < EMOTION_CONFIG["reset_threshold"]:
            mood = "calm"
            intensity = 0.0
        return {
            "mood": mood if mood in MOOD_LABELS else "calm",
            "intensity": intensity,
            "updated_at": state.get("updated_at", now_ts),
        }

    def _apply_event(self, state: dict, target: str, now_ts: float) -> dict:
        current = state.get("mood", "calm")
        intensity = float(state.get("intensity", 0.0))
        max_intensity = float(EMOTION_CONFIG["max_intensity"])
        reset_threshold = float(EMOTION_CONFIG["reset_threshold"])
        step = float(EMOTION_CONFIG["step_delta"])
        oppose = float(EMOTION_CONFIG["oppose_decay"])
        # 新心情的启动强度必须高于回落阈值，否则刚触发的心境会在任意时间衰减后
        # 立刻落到阈值以下而消失。保留计划默认参数，额外加一个实现层的最小启动值。
        activation_intensity = max(step, reset_threshold + 0.05)

        if target == "calm":
            if current == "calm":
                return {"mood": "calm", "intensity": 0.0, "updated_at": now_ts}
            new_intensity = max(0.0, intensity - oppose)
            if new_intensity < reset_threshold:
                return {"mood": "calm", "intensity": 0.0, "updated_at": now_ts}
            return {
                "mood": current,
                "intensity": min(max_intensity, new_intensity),
                "updated_at": now_ts,
            }

        target_cap = max_intensity
        if target == "tired":
            target_cap = min(target_cap, float(EMOTION_CONFIG["tired_max_intensity"]))

        if current == "calm" or intensity < reset_threshold:
            return {
                "mood": target,
                "intensity": min(activation_intensity, target_cap),
                "updated_at": now_ts,
            }
        if current == target:
            return {
                "mood": target,
                "intensity": min(target_cap, intensity + step),
                "updated_at": now_ts,
            }
        if _MOOD_GROUPS.get(current) == _MOOD_GROUPS.get(target):
            return {
                "mood": target,
                "intensity": min(target_cap, intensity + step),
                "updated_at": now_ts,
            }

        # 方向相反：先削弱当前心情，低于阈值后才切换到目标心情。
        new_intensity = max(0.0, intensity - oppose)
        if new_intensity < reset_threshold:
            return {
                "mood": target,
                "intensity": min(activation_intensity, target_cap),
                "updated_at": now_ts,
            }
        return {
            "mood": current,
            "intensity": min(max_intensity, new_intensity),
            "updated_at": now_ts,
        }

    def _night_tired_due(self, now: datetime, session_turns: int) -> bool:
        hour = now.hour + now.minute / 60.0
        return (
            hour >= float(EMOTION_CONFIG["tired_after_hour"])
            and int(session_turns or 0) >= int(EMOTION_CONFIG["tired_min_turns"])
        )

    def _intensity_level(self, mood: str, intensity: float) -> str:
        if mood == "calm" or intensity <= 0:
            return "无"
        if intensity < 0.35:
            return "略微"
        if intensity <= 0.65:
            return "比较"
        return "明显"

    def _metadata(self, state: dict, user_emotion_ref: dict) -> dict:
        mood = state.get("mood", "calm")
        intensity = float(state.get("intensity", 0.0))
        return {
            "mood": mood,
            "mood_label": MOOD_LABELS.get(mood, "平静"),
            "intensity_level": self._intensity_level(mood, intensity),
            "user_emotion_ref": copy.deepcopy(user_emotion_ref),
        }

    @staticmethod
    def _neutral_ref() -> dict:
        return {"label": "neutral", "confidence": 0.0}

    # ---------- 对外 ----------

    def get_emotion(self, user_id: str, now: Optional[datetime] = None) -> dict:
        """读取当前心情；衰减在读取时惰性计算。"""
        now_dt = now or datetime.now().astimezone()
        now_ts = now_dt.timestamp()
        with self._lock:
            state = self._decayed(self._users.get(user_id), now_ts)
            user_ref = self._last_turns.get(user_id, self._neutral_ref())
            return self._metadata(state, user_ref)

    def prepare_turn(
        self,
        user_id: str,
        message: str,
        now: Optional[datetime] = None,
        session_turns: int = 1,
    ) -> dict:
        """每轮请求前更新用户情绪和小星心情，返回本轮元数据。"""
        now_dt = now or datetime.now().astimezone()
        now_ts = now_dt.timestamp()
        analysis = detect_user_emotion(message)
        art_disrespected = detect_art_disrespect(message)

        user_ref = self._neutral_ref()
        target_mood = None
        if (
            analysis.get("label") != "neutral"
            and float(analysis.get("confidence", 0.0)) >= float(EMOTION_CONFIG["confidence_min"])
        ):
            user_ref = {
                "label": analysis["label"],
                "confidence": float(analysis["confidence"]),
            }
            target_mood = _SIGNAL_TO_MOOD.get(analysis.get("signal"))
        if art_disrespected:
            # 价值观被正面冲撞时，她自己的情绪优先于对用户情绪的镜像调节。
            target_mood = "upset"

        with self._lock:
            state = self._decayed(self._users.get(user_id), now_ts)
            updated = False
            if target_mood:
                state = self._apply_event(state, target_mood, now_ts)
                updated = True
            elif (
                self._night_tired_due(now_dt, session_turns)
                and state.get("mood") not in {"worried", "upset"}
            ):
                state = self._apply_event(state, "tired", now_ts)
                updated = True

            if not updated:
                # 即使没有新事件，也把本轮衰减后的状态落盘，避免下次从旧时间重复衰减。
                state = {
                    "mood": state.get("mood", "calm"),
                    "intensity": float(state.get("intensity", 0.0)),
                    "updated_at": now_ts,
                }
            self._users[user_id] = state
            self._last_turns[user_id] = user_ref
            self._save()
            return self._metadata(state, user_ref)

    def reset(self, user_id: str, now: Optional[datetime] = None) -> dict:
        """清空对话/记忆时把心情重置为平静，并清除本轮用户情绪参考。"""
        now_dt = now or datetime.now().astimezone()
        with self._lock:
            state = self._default_state(now_dt.timestamp())
            self._users[user_id] = state
            self._last_turns.pop(user_id, None)
            self._save()
            return self._metadata(state, self._neutral_ref())

    def build_prompt_text(self, meta: dict, relationship_status=None, restrained=False) -> str:
        """把结构化情绪元数据转成模型可读的自然语言上下文。"""
        mood = meta.get("mood", "calm")
        mood_label = meta.get("mood_label") or MOOD_LABELS.get(mood, "平静")
        level = meta.get("intensity_level") or "无"
        if mood == "calm":
            mood_text = "平静"
        else:
            mood_text = f"{mood_label}（{level}）"

        ref = meta.get("user_emotion_ref") or self._neutral_ref()
        ref_label = ref.get("label", "neutral")
        if ref_label == "neutral":
            ref_text = "未检测到明确情绪信号"
        else:
            ref_text = f"{USER_EMOTION_LABELS.get(ref_label, '中性')}（仅作参考，以用户原话为准）"

        text = (
            "情绪状态（只用于自然调整语气，不要向用户播报标签、程度或数值）：\n"
            f"小星当前心情：{mood_text}。\n"
            f"本轮用户情绪参考：{ref_text}。\n"
            "心情不能越过固定人设、安全边界、时间、记忆和事实；"
            "不要用情绪制造愧疚、索要安慰或阻止用户离开。"
        )
        if mood == "shy" and (relationship_status == "friends" or restrained):
            text += "\n害羞只影响语气，不改变关系，不暗示接受表白或要求亲近。"
        elif mood == "shy":
            text += (
                "\n这轮是知夏带来的害羞和开心：可以脸红、轻声或有点小慌乱，"
                "但要真诚地接受他的亲近，不要冷淡推开或否认。"
            )
        elif mood == "upset":
            text += (
                "\n这轮心里在生气，但不会大吵大闹：语气会更平静克制，"
                "语气词明显减少，更侧重陈述事实和自己的立场，不要说教或阴阳怪气。"
            )
        return text
