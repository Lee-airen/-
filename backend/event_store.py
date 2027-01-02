"""Event index. Persisted alongside source facts in one atomic snapshot."""
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fact_extractor import _DAY, _TIME_MARKER

ZONE = ZoneInfo("Asia/Shanghai")
CLOSED = {"done", "cancelled", "expired"}
_CHANGE = re.compile(r"改到|改成|改在|推迟到?|延期到?|提前到|挪到|改期|更正")
_CANCEL = re.compile(r"取消了?|不去了|不办了|不用去了|作废了|不参加了|不再(?:去|参加|参与|举办)")
_DONE = re.compile(r"结束了|完成了|考完了|演完了|比完了|面试完了|答辩完了|已经通过|通过了|已结束|已完成|拿到结果|结果出来了")
_UNCERTAIN = re.compile(r"[?？吗]|如果|要是|可能|也许|等.+(?:再|就)|计划取消|打算取消|别提|不要提|不想聊|还没|没(?:有)?(?:取消|结束|完成|改|考完)|并未|不是|听说|(?:朋友|同事|同学|室友|他|她)的")
_PROMISE = re.compile(r"告诉你|跟你说|给你看|和你说|通知你|再联系你")
_GENERIC = {"参加", "准备", "明天", "今天", "昨天", "后天", "晚上", "上午", "下午", "一起", "下周", "这周", "计划", "已经", "到时", "时候", "要去", "还有", "我们"}


def date_window(text, stamp):
    """Half-open local calendar window. Never use creation age as a due date."""
    tokens = re.findall(_DAY, text)
    if len(tokens) != 1:
        return None
    token = tokens[0]
    local = datetime.fromtimestamp(stamp, ZONE)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    offset = {"今天": 0, "今晚": 0, "明天": 1, "明早": 1, "明晚": 1, "后天": 2, "大后天": 3}.get(token)
    days = 1
    if "周" in token or "星期" in token:
        day = "一二三四五六日".find(token[-1].replace("天", "日"))
        if day < 0:
            day, days = (5, 2) if token.endswith("末") else (0, 7)
        offset = day - local.weekday()
        if token.startswith("下") or (offset + days <= 0 and token.startswith(("周", "星期"))):
            offset += 7
    parts = re.fullmatch(r"(\d+)月(\d+)[日号]", token)
    if parts:
        month, day = map(int, parts.groups())
        try:
            target = start.replace(year=start.year + int(month < start.month), month=month, day=day)
        except ValueError:
            return None
        offset = (target - start).days
    if offset is None or offset + days <= 0:
        return None
    begin = start + timedelta(days=offset)
    return [begin.timestamp(), (begin + timedelta(days=days)).timestamp()]


# 不依赖“的”字判断归属。第三方近况不能关闭本人事件或使本人在途补记失效。
_OTHER_ACTOR = re.compile(
    r"(?:^|[，。！？、\s,]|听说|刚才|今天|昨天|明天|说|看到|告诉我)"
    r"(?:[他她你]|(?:我的?)?(?:朋友|室友|同学|同事|舍友|队友|同桌|学长|学姐|弟弟|妹妹|哥哥|姐姐)(?!聚会|会))"
)


def reported_event(text, value=""):
    if not (_OTHER_ACTOR.search(text) or re.search(r"[“”「」\"‘’]", text)):
        return False
    if value:
        # 同一句可分别介绍室友和自己的安排。只接受有独立原文依据的分句。
        clauses = re.split(r"[，,。；;！？!?\n]", text)
        evidence = [part for part in clauses if value in part]
        if evidence and all(not reported_event(part) for part in evidence):
            return False
    return True


def action(text):
    if reported_event(text):
        return None
    if _UNCERTAIN.search(text) or re.search(r"别(?:再)?取消|不要取消|未取消|不取消|不(?:想|要)再?(?:聊|提|谈|问)|还没决定", text):
        return None
    if _CHANGE.search(text):
        return "reschedule"
    if _CANCEL.search(text):
        return "cancelled"
    if _DONE.search(text):
        return "done"
    return None


def transition(event, change, now, *, window=None, valid_until=None):
    """Pure transition. Closed instances never reopen from an old extraction."""
    if event["status"] in CLOSED:
        return event
    if event["valid_until"] <= now:
        change = "expired"
    if change == "reschedule":
        return dict(event, status="open", window=window, updated_at=now,
                    followed_at=None, valid_until=valid_until, revision=event["revision"]+1)
    if change == "followed" and event["status"] == "open":
        return dict(event, status=change, followed_at=now, updated_at=now)
    if change in CLOSED:
        return dict(event, status=change, updated_at=now)
    return event


def terms(text):
    text = _TIME_MARKER.sub("", text)
    return {text[i:i+2] for i in range(len(text)-1)} - _GENERIC


def match_source(facts, text, now):
    """An ambiguous correction must not affect two occurrences of the same event."""
    scored = [(len(terms(f["value"]) & terms(text)), f) for f in facts]
    best = max((score for score, _ in scored), default=0)
    if not best:
        if len(facts) == 1 and re.fullmatch(r"(?:这件事|那个|那场|它)?(?:取消了|结束了|完成了|改到.+)[。！]?", text):
            return facts[0]
        return None
    matches = [f for score, f in scored if score == best]
    old = _CHANGE.split(text)[0]
    target = date_window(old, now)
    if target:
        dated = [f for f in matches if date_window(f["value"], f["ts"]) == target]
        matches = dated
    return matches[0] if len(matches) == 1 else None


class EventStore:
    """Only metadata is persisted. Content is joined by source ID at read time."""
    def __init__(self):
        self.rows = {}

    def attach(self, uid, fact):
        stamp = fact["ts"]
        source = fact["id"]
        kind = "waiting" if _PROMISE.search(fact["value"]) else fact["slot"]
        reference = fact.get("reference_date")
        anchor = datetime.fromisoformat(reference).replace(tzinfo=ZONE).timestamp() if reference else stamp
        window = date_window(fact["value"], anchor)
        row = dict(id=source, user_id=uid, kind=kind, source_memory_id=source,
                   evidence_ref=source, confidence="high", window=window, status="open",
                   revision=0, created_at=stamp, updated_at=stamp, followed_at=None,
                   valid_until=fact.get("expires_at", stamp + 3*86400))
        self.rows.setdefault(uid, {})[source] = row
        return row

    def prune(self, users):
        for uid, rows in list(self.rows.items()):
            ids = {f["id"] for f in users.get(uid, [])}
            self.rows[uid] = {key: v for key, v in rows.items() if key in ids}
            if not self.rows[uid]:
                del self.rows[uid]

    def update(self, uid, facts, text, now):
        change = action(text)
        if not change:
            return False
        rows = self.rows.get(uid, {})
        active = [f for f in facts if f["id"] in rows and rows[f["id"]]["status"] not in CLOSED
                  and rows[f["id"]]["valid_until"] > now]
        fact = match_source(active, text, now)
        if not fact:
            return False
        key = fact["id"]
        event = rows[key]
        if change == "reschedule":
            new_date = _CHANGE.split(text)[-1]
            marker = _TIME_MARKER.search(new_date)
            window = date_window(new_date, now)
            until = max(now+3*86400, window[1]+86400 if window else 0)
            label = marker[0] if marker else "日期待定"
            fact.update(value=label + _TIME_MARKER.sub("", fact["value"]), raw=text, ts=now,
                        recorded_at=datetime.fromtimestamp(now, ZONE).isoformat(),
                        reference_date=datetime.fromtimestamp(now, ZONE).date().isoformat(),
                        expires_at=until)
            rows[key] = transition(event, change, now, window=window, valid_until=until)
        else:
            rows[key] = transition(event, change, now)
        return True
