"""
跨会话的“上次聊到哪”：隔了一段时间再回来时，给小星一句轻提示，让她像真人一样顺口接上。

纯函数、无网络、无额外模型调用：
- 距上一条消息超过 HANDOFF_GAP_SECONDS（2 小时）才算新会话；超过 HANDOFF_MAX_AGE_SECONDS（7 天）就不再提旧事；
- 找最近一条有内容的用户消息（跳过“嗯嗯/晚安/你好”这类短回应、道别、纯问候）及紧随其后的回复；
- 只给一句可选提示，明确允许“接不上就顺着眼前的话说，别像在复述聊天记录”。
"""

from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo
import re

from response_policy import decide_turn, detect_exit_intent, is_farewell_message, is_greeting_message, is_low_energy_message
from event_store import action

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
HANDOFF_GAP_SECONDS = 2 * 60 * 60
HANDOFF_MAX_AGE_SECONDS = 7 * 24 * 3600
_EXCERPT_CHARS = 36

# 纯确认/应答词：整条消息只由这些词（可带标点）组成时，没有独立延续价值。
_ACK_TOKEN_RE = re.compile(
    r"^(?:好的?|我?(?:知道了?|明白了?|懂了|收到(?:了)?)|嗯+|哦+|噢+|喔+|行|可以|好吧?|"
    r"谢谢|多谢|哈哈+|嘿嘿+|呵呵|好嘞|好哒|ok|okay)$",
    re.IGNORECASE,
)
# 纯问时间/日期/星期：不包含其它实质信息才算“无内容”。
_PURE_TIME_QUERY_RE = re.compile(
    r"^(?:小星姐?[，,\s]*)?(?:请问|那个|话说)?[，,\s]*"
    r"(?:现在|当前|目前|今天|今日)?[，,\s]*(?:是)?[，,\s]*"
    r"(?:几点(?:钟)?(?:了)?|多少点(?:了)?|什么时间(?:了)?|几号(?:了)?|"
    r"几月几号(?:了)?|星期几(?:了)?|周几(?:了)?)"
    r"(?:了|啦|呀|啊|呢)?$"
)


def _is_ack_only(content: str) -> bool:
    """整条消息只由确认/应答词组成（如“好的，我知道了”“嗯嗯”）→ 无独立延续价值。"""
    parts = [part for part in re.split(r"[\s，,。.!！?？~～…、；;:：]+", content or "") if part]
    return bool(parts) and all(_ACK_TOKEN_RE.match(part) for part in parts)


def _is_pure_time_query(content: str) -> bool:
    """只问当前时间/日期/星期，不含其它实质信息。"""
    core = re.sub(r"[\s，,。.!！?？~～…]+$", "", (content or "").strip())
    return bool(core) and bool(_PURE_TIME_QUERY_RE.match(core))


def _excerpt(text: str, limit: int = _EXCERPT_CHARS) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _gap_label(now_ts: float, last_ts: float) -> str:
    try:
        now_day = datetime.fromtimestamp(now_ts, SHANGHAI_TZ).date()
        last_day = datetime.fromtimestamp(last_ts, SHANGHAI_TZ).date()
        day_diff = (now_day - last_day).days
    except (OverflowError, OSError, ValueError):
        day_diff = 0
    if day_diff <= 0:
        return "今天早些时候"
    if day_diff == 1:
        return "昨天"
    return "前几天"


def _last_substantive_exchange(history):
    """从历史里找最近一条有内容的用户消息，以及紧随其后的助手回复。"""
    items = [m for m in (history or []) if isinstance(m, dict)]
    for index in range(len(items) - 1, -1, -1):
        message = items[index]
        if message.get("role") != "user":
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        if detect_exit_intent(content) == "refusal" or action(content):
            return None
        if (
            is_low_energy_message(content)
            or is_farewell_message(content)
            or is_greeting_message(content)
            or _is_ack_only(content)
            or _is_pure_time_query(content)
        ):
            continue
        reply = ""
        if (index + 1 < len(items) and items[index + 1].get("role") == "assistant"
                and items[index + 1].get("source") != "fallback"):
            reply = str(items[index + 1].get("content") or "").strip()
        return content, reply
    return None


def build_session_handoff_hint(
    history,
    now_ts: float,
    user_message: str = "",
    boundary_cooldown: bool = False,
    intent=None,
) -> Optional[str]:
    """新会话第一轮返回一句“上次聊到哪”的提示；非新会话/无旧事/冷却中返回 None。"""
    intent = intent or decide_turn(user_message, history)
    if boundary_cooldown or not history or intent.quiet or intent.topic_paused:
        return None
    if user_message and (
        is_low_energy_message(user_message) or is_farewell_message(user_message)
    ):
        return None

    items = [
        m for m in history
        if isinstance(m, dict) and isinstance(m.get("ts"), (int, float))
    ]
    if not items:
        return None
    last_ts = float(items[-1]["ts"])
    gap = float(now_ts) - last_ts
    if gap <= HANDOFF_GAP_SECONDS or gap > HANDOFF_MAX_AGE_SECONDS:
        return None

    exchange = _last_substantive_exchange(history)
    if not exchange:
        return None
    user_text, reply_text = exchange
    when = _gap_label(now_ts, last_ts)
    user_excerpt = _excerpt(user_text)
    if reply_text:
        detail = f"知夏说“{user_excerpt}”，你回了“{_excerpt(reply_text)}”"
    else:
        detail = f"知夏说“{user_excerpt}”"
    return (
        f"- 上次（{when}）你们聊到：{detail}。现在是隔了一段时间后的新一轮，"
        "如果接得上，可以像平时一样顺口问一句后来怎么样了，或者自然提一句；"
        "接不上、或者对方不想接着聊，就顺着眼前的话说，别像在复述聊天记录。"
    )
