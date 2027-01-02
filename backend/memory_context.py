"""Deterministic per-turn selection. Inputs are snapshots, never stores or clients."""
import math
import re
from datetime import datetime, timezone, timedelta

import memory_privacy as privacy
from memory_intent import question_slots
from response_policy import decide_turn

_ZONE = timezone(timedelta(hours=8))
_EXPLICIT = re.compile(r"记得|记不记得|还记|什么|哪|多少|来着|帮我回忆|说过")
_INTENTS = {
    "pet": r"宠物|养的|小动物",
    "agreement": r"说好|约定|约好|答应",
    "job": r"工作|职业|实习",
    "school": r"学校|专业|读什么",
    "dislike": r"讨厌|不喜欢|受不了",
    "hobby": r"(?<!不)喜欢|兴趣|爱好|运动",
    "family": r"家人|爸爸|妈妈|姐姐|妹妹|弟弟|哥哥|亲友|室友",
    "birthday": r"生日|出生",
    "goal": r"目标|准备|打算|计划",
    "recent_event": r"安排|近期|最近|明天|后天|下周|周末",
}
_SINGLE = {"name", "hometown", "location", "school", "job", "age", "birthday", "year"}
_PRIORITY = {"goal", "agreement", "follow_up"}
_SOURCE = {"user_stated": "用户陈述", "model_extracted": "原文抽取，保留原意",
           "model_inferred": "模型推断，待确认",
           "imported": "导入记录", "unknown": "来源未知，待确认"}
_DATE = re.compile(r"^\d{4}-\d\d-\d\d")


def _stamp(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 0 <= value < 253402214400 and math.isfinite(value):
            return float(value)
    if isinstance(value, str) and _DATE.match(value):
        try:
            parsed = datetime.fromisoformat(value)
            return _stamp((parsed if parsed.tzinfo else parsed.replace(tzinfo=_ZONE)).timestamp())
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _grams(text):
    return set(zip(text, text[1:]))


def _conflict_key(item):
    slot = item["slot"]
    if slot in _SINGLE:
        return ("single", slot)
    if slot in ("hobby", "dislike"):
        return ("preference", privacy.canonical(slot, item["value"]))
    return (slot, item["value"])


def _line(item):
    date = datetime.fromtimestamp(item["ts"], _ZONE).date() if item["ts"] else "时间未知"
    return f"{item['memory']}〔{_SOURCE[item['source']]}，{date}〕"


def build_memory_context(user_message, now, history=(), structured_facts=(), summary=None,
                         events=(), proactive_recall_candidate=None, session_handoff_candidate=None,
                         relationship_status=None, emotion=None, budget=None, *, deleted_ids=(), intent=None):
    """Select only supplied candidates. Summary and persona are never evidence of new facts."""
    query = user_message if isinstance(user_message, str) else ""
    stamp = _stamp(now.timestamp() if isinstance(now, datetime) and now.tzinfo else now)
    if stamp is None:
        raise ValueError("now must be a timezone-aware datetime or Unix timestamp")
    budget = budget if isinstance(budget, dict) else {}
    def limit(key, default):
        n = budget.get(key, default)
        return max(0, n) if type(n) is int else default

    max_items, max_chars = limit("max_items", 6), limit("max_chars", 500)
    rows = [r for r in history if isinstance(r, dict)] if isinstance(history, (list, tuple)) else []
    recent = "\n".join(str(r.get("content", "")) for r in rows[-10:])
    intent = intent or decide_turn(query, rows)
    quiet = intent.quiet
    requested = question_slots(query)
    intents = requested or {key for key, regex in _INTENTS.items() if re.search(regex, query)}
    query_grams = _grams(query)
    blocked_ids = {str(v) for v in deleted_ids} if isinstance(deleted_ids, (set, list, tuple)) else set()
    raw = []
    for group in (structured_facts, events):
        if isinstance(group, (tuple, list)):
            raw.extend(("structured", f) for f in group)
    if proactive_recall_candidate:
        raw.append(("recall", proactive_recall_candidate))
    if session_handoff_candidate:
        hint = session_handoff_candidate
        if isinstance(hint, str):
            hint = dict(id="handoff", slot="handoff", value=hint, hint=hint, source="user_stated",
                        updated_at=rows[-1].get("ts") if rows else None)
        raw.append(("handoff", hint))
    suppressed, candidates, cut = [], [], []
    def reject(uid, reason):
        entry = {"id": uid, "reason": reason}
        suppressed.append(entry)
        if reason in ("duplicate", "max_items", "max_chars"):
            cut.append(entry)

    for index, (kind, fact) in enumerate(raw):
        if not isinstance(fact, dict):
            reject(str(index), "malformed")
            continue
        uid = str(fact.get("id") or f"{kind}-{index}")
        slot = fact.get("slot") or "other"
        memory = fact.get("memory", "")
        if not isinstance(memory, str) or not isinstance(slot, str):
            reject(uid, "malformed")
            continue
        value = fact.get("value", memory.split("：", 1)[-1])
        hint = fact.get("hint", "") if kind != "structured" else ""
        if not isinstance(value, str) or not value.strip() or not isinstance(hint, str):
            reject(uid, "malformed")
            continue
        value = value.strip()
        memory = memory or (value if kind == "handoff" else f"{slot}：{value}")
        expiry = fact.get("valid_until")
        if expiry is None:
            expiry = fact.get("expires_at")
        confidence = fact.get("confidence", "medium")
        source = fact.get("fact_source", fact.get("source"))
        if not isinstance(source, str) or source not in _SOURCE:
            source = "unknown"
        if uid in blocked_ids or fact.get("deleted_at") or fact.get("status", "active") not in ("active", "open"):
            reject(uid, "inactive")
        elif intent.topic_paused and (kind != "structured" or
                                      any(s in memory for s in intent.excluded_topics)):
            reject(uid, "quiet")
        elif fact.get("opt_out") or quiet:
            reject(uid, "opt_out" if fact.get("opt_out") or privacy.opt_out(query) else "quiet")
        elif (slot == "hobby" and not requested and re.search(r"喜欢(?:哪[个种款一]|什么样的).{1,10}", query)
              and not query_grams.intersection(_grams(value))):
            # A specific preference question is not answered by any unrelated leisure activity.
            reject(uid, "off_topic")
        elif expiry is not None and (_stamp(expiry) or 0) <= stamp:
            reject(uid, "expired")
        elif fact.get("sensitivity", "normal") != "normal" or any(
            privacy.blocked(v) for v in (value, memory, hint, str(fact.get("evidence", "")))
        ):
            reject(uid, "sensitive")
        elif confidence not in ("high", "medium"):
            reject(uid, "confidence")
        elif kind != "handoff" and value in recent and not requested and not _EXPLICIT.search(query):
            reject(uid, "recent")
        elif (kind == "structured" and intents and slot not in intents
              and not query_grams.intersection(_grams(value))):
            reject(uid, "off_topic")
        else:
            ts = _stamp(fact.get("updated_at") or fact.get("recorded_at") or fact.get("ts")) or 0
            age = max(0, stamp - ts) / 86400 if ts else None
            overlap = len(query_grams & _grams(memory))
            priority = slot in _PRIORITY or (slot == "recent_event" and fact.get("status") == "open")
            score = (min(overlap, 6) * 3 + (4 if value in query else 0) + (3 if slot in intents else 0) +
                     (2 if confidence == "high" else 0) + (1 / (1 + age) if age is not None else 0))
            candidates.append(dict(id=uid, source_type=kind, sources=[kind], slot=slot, value=value,
                                   memory=memory, source=source, confidence=confidence, ts=ts,
                                   age_days=age, priority=priority, score=score, hint=hint,
                                   usage="confirm" if source in ("unknown", "model_inferred") else "natural_use",
                                   reason="important" if priority else kind))

    winners = {}
    for item in sorted(candidates, key=lambda f: (f["ts"], f["confidence"] == "high"), reverse=True):
        key = _conflict_key(item)
        first = winners.get(key)
        if first is None:
            winners[key] = item
        elif item["slot"] == first["slot"] and item["value"] == first["value"]:
            if item["source_type"] not in first["sources"]:
                first["sources"].append(item["source_type"])
            reject(item["id"], "duplicate")
        else:
            reject(item["id"], "conflict")
    selected, lines, hints = [], [], {}
    used = 0
    ranked = sorted(winners.values(), key=lambda f: (f["slot"] in requested, f["priority"],
                                                     f["score"], f["ts"]), reverse=True)
    for item in ranked:
        kind = item["source_type"]
        line = _line(item)
        if item["hint"] and item["hint"] not in line:
            line += "\n" + item["hint"]
        cost = len(line) + bool(lines)
        if len(selected) >= max_items:
            reject(item["id"], "max_items")
        elif used + cost > max_chars:
            reject(item["id"], "max_chars")
        else:
            used += cost
            item["line"] = _line(item)
            selected.append(item)
            lines.append(line)
            if kind != "structured":
                hints[kind] = item["hint"] or item["line"]
    return dict(selected=selected, suppressed=suppressed, grounding_lines=lines,
                recall_hint=hints.get("recall"), handoff_hint=hints.get("handoff"),
                diagnostics=dict(sources=[kind for kind, _ in raw], selected_count=len(selected),
                                 budget_used=used, cut_items=cut, quiet=quiet))
