"""
记忆的“主动想起”：把长期记忆从被动检索升级为适时自然提起。

纯函数、无网络、无额外模型调用，只产出一句轻提示交给本轮表达策略：
  - 跳过档案卡已固定展示的槽位（名字/现居地/老家/年份）；
  - 本轮检索结果（other_memories）里已经带出的不重复提醒；
  - 最近对话里刚提过的（值出现在最近若干条消息里）不再提；
  - 两种触发：
      1) 相关：用户这句话和某条记忆有二元组重合（而检索没带出来），可以顺口接上；
      2) 节奏：每 RECALL_CADENCE_TURNS 轮用户消息，提醒一件值得惦记的旧事
         （约定/近期事件/计划/生日/亲友/宠物/学校/工作优先）。
  - 提示里明确允许“接不上就别硬提”，不强迫模型每轮都提。
"""

from typing import Optional

from memory_manager import _bigrams

RECALL_CADENCE_TURNS = 6
RECALL_LOOKBACK_MESSAGES = 10
_SKIP_SLOTS = frozenset({"name", "location", "hometown", "year"})
# 越靠前越值得被主动想起：约定、近期事件、计划这类“惦记”比泛泛爱好更有陪伴感。
_PRIORITY_SLOTS = (
    "agreement",
    "recent_event",
    "goal",
    "birthday",
    "family",
    "pet",
    "school",
    "job",
    "hobby",
    "dislike",
    "age",
    "other",
)


def _fact_text(item: dict) -> str:
    return str(item.get("memory") or "").strip()


def _fact_value(text: str) -> str:
    return text.split("：", 1)[-1].strip() if "：" in text else text.strip()


def _recently_mentioned(text: str, history, lookback: int = RECALL_LOOKBACK_MESSAGES) -> bool:
    value = _fact_value(text)
    if not value:
        return True
    for message in (history or [])[-lookback:]:
        if not isinstance(message, dict):
            continue
        if value in str(message.get("content") or ""):
            return True
    return False


def _relevance(item: dict, user_message: str) -> int:
    return len(_bigrams(_fact_value(_fact_text(item))) & _bigrams(user_message or ""))


def select_recall_fact(
    facts: list,
    user_message: str,
    history=None,
    other_memories=None,
    turn_count: int = 1,
    boundary_cooldown: bool = False,
) -> Optional[tuple]:
    """返回 (fact, reason) 或 None；reason 为 'related' 或 'periodic'。"""
    if boundary_cooldown or not facts:
        return None

    shown = {str(m).strip() for m in (other_memories or [])}
    candidates = []
    for item in facts:
        if not isinstance(item, dict):
            continue
        slot = item.get("slot")
        event = item.get("event")
        if event and (event["kind"] == "waiting" or event["status"] != "open"):
            continue
        text = _fact_text(item)
        if not text or slot in _SKIP_SLOTS:
            continue
        if text in shown:
            continue
        if _recently_mentioned(text, history):
            continue
        candidates.append(item)
    if not candidates:
        return None

    # 1) 相关：当前话题和某条记忆有重合，优先顺口接上
    relevant = []
    for item in candidates:
        score = _relevance(item, user_message)
        if score > 0:
            relevant.append((score, str(item.get("recorded_at") or ""), item))
    if relevant:
        relevant.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
        return relevant[0][2], "related"

    # 2) 节奏：每 RECALL_CADENCE_TURNS 轮用户消息提醒一件旧事
    if turn_count <= 0 or turn_count % RECALL_CADENCE_TURNS != 0:
        return None
    ordered = sorted(candidates, key=lambda it: str(it.get("recorded_at") or ""), reverse=True)
    ordered.sort(
        key=lambda it: _PRIORITY_SLOTS.index(it.get("slot"))
        if it.get("slot") in _PRIORITY_SLOTS
        else len(_PRIORITY_SLOTS)
    )
    return ordered[0], "periodic"


def build_recall_hint(fact: dict, reason: str = "periodic") -> str:
    text = _fact_text(fact)
    if reason == "related":
        return (
            f"- 你记得知夏提过：{text}。他刚才的话正好挨着这件事，可以自然顺口带一句，"
            "像忽然想起来那样；别像在复述档案，也别硬扯。"
        )
    return (
        f"- 你记得知夏之前提过：{text}。如果和现在聊的接得上，可以自然提一句；"
        "接不上就放在心里，别为了提而提。"
    )


def build_proactive_recall_hint(
    facts: list,
    user_message: str,
    history=None,
    other_memories=None,
    turn_count: int = 1,
    boundary_cooldown: bool = False,
) -> Optional[str]:
    picked = select_recall_fact(
        facts,
        user_message,
        history=history,
        other_memories=other_memories,
        turn_count=turn_count,
        boundary_cooldown=boundary_cooldown,
    )
    if not picked:
        return None
    fact, reason = picked
    return build_recall_hint(fact, reason)
