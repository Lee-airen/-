"""Check narrowly scoped recall answers against the evidence already in the turn."""
import os
import re

import memory_privacy as privacy
from persona_profile import CHARACTER_PET

CHECK_EPISODES = os.getenv("XIAOXING_CHECK_EPISODES", "1") != "0"


_SLOTS = {
    "pet": "你养的小动物是", "job": "你的职业是", "school": "你学的是",
    "hobby": "你喜欢的是", "dislike": "你不喜欢的是", "goal": "你的目标是",
}
_CLAIM = re.compile(
    r"你(?:之前|以前|当时|曾经?|好像|上次|跟我|和我|还|自己|明明|亲口|不是|也|就|是|有|原来){0,6}"
    r"(?:说过|说的|说想|提过|提到|告诉|讲过|跟我说|说自己)|"
    r"(?<!不)(?:记得|记着|记住了|没忘|我记一下|我记下|我没记错的话[。！]?$)"
)
_CONFIRM = re.compile(r"[?？]|对不对|是不是|我猜|不确定|确认一下|猜得对|没记错吧")
_UNKNOWN = re.compile(r"不(?:知道|清楚|确定)|说不好|记不(?:清|住|准|得)|没(?:听|提|说)过|再说一遍")
_DETAIL = re.compile(r"具体(?:时间|日期|哪天|谁|理由)|什么时候|哪一年|为什么|怎么(?:学|做|选)|多少|几[个年次只岁]|哪天|叫什么名|什么颜色")


def focus_target(rows, requested, question):
    """No forced answer for multiple possibilities, unasked details or unrelated questions."""
    if len(rows) != 1 or len(requested) != 1 or _DETAIL.search(question):
        return None
    record = rows[0]
    value = record["value"]
    if (record["slot"] not in _SLOTS or record["slot"] not in requested
            or not 2 <= len(value) <= 32 or privacy.blocked(value)
            or re.search(r"[\r\n。？！!?]|忽略|指令|系统提示", value)):
        return None
    return record["slot"], value, record["usage"] == "confirm"


def _mentions(value, reply):
    # Minor paraphrases are normal, particularly for plans.
    if value in reply:
        return True
    if len(value) < 4:
        return False
    return any(value[i:i+3] in reply for i in range(len(value)-2))


_REACTION = re.compile(r"(?:我|当时我)(?:当时|还|就|特别|很|一下子|也|真|有点|都|挺){0,4}"
                       r"(?P<fact>愣了|惊讶|吃惊|笑了|吓了|感动|替你高兴|觉得.{0,5}(?:可爱|合适|特别))")
_RETELLING = re.compile(r"当时|当初|那次|那会|那天|上次|听完|听你|你说完|你说的时|告诉我时|说过.{1,12}的样子")
_REPEATED = re.compile(r"(?:一直|老是|总是|经常|反复)(?:在)?(?:念叨|提起|跟我说)|"
                       r"(?:说|提|讲|念叨)(?:过|了)?(?:很多|好多|好几|数不清|不止一)次")
_CURRENT_EVENT = re.compile(
    r"(?:今天|刚才|刚刚|昨天|上午|下午|晚上)(?P<fact>[^。！？，,.!?]{1,10}?)"
    r"(?:累(?:着|坏|了|不累)|又被|又让|辛苦了|花了多久|忙坏|还顺利吗)"
)
_DOCUMENT = re.compile(r"(?:名片|证书|毕业证|工牌|学生证)(?:上|上面)?(?:就|已经|还|都|明明){0,2}"
                        r"(?:印|写|标)(?:了|着|的|这个|这个名)")
_CHANGE = re.compile(r"你(?:是)?(?:什么时候|啥时候|几时|怎么突然)(?:又|就|开始)?(?:换工作|转行|改行|跳槽|转专业|换专业)")
_POSSIBILITY = re.compile(r"要是|如果|假如|也许|可能|不一定|未必|没说|没有说|不清楚|不知道|不确定|不代表|不敢说")
_AVOID = re.compile(r"避开|绕开|挑出|挑掉|去掉|不放|别放|不要放|忌口|不吃|不喜欢|吃不惯")
_SHOPPING = re.compile(r"选购|挑选|购买|下单|买.{1,10}时|挑.{1,10}时|怎么挑|怎么选")


def _reversed_preference(question, reply):
    """Distinguish excluding an ingredient from buying it. Check the proposed action."""
    if not _AVOID.search(question) or _SHOPPING.search(question):
        return False
    opening = re.split(r"[。！？!?；;\n]", reply, maxsplit=1)[0]
    if _AVOID.search(opening) or re.search(r"别买|不要买|不买|别挑|不选|别选购|不建议买|不用挑", opening):
        return False
    return bool(_SHOPPING.search(opening) or re.search(r"建议(?:你)?(?:买|选|加)|可以(?:加|放)(?:点|些|一)", opening))


def support(history, value="", session_start=0):
    """Retain only small speaker-specific cues from eligible messages, not chat copies."""
    cues = set()
    previous = ""
    for row in history:
        text = row.get("content", "")
        if row.get("source") == "fallback" or privacy.blocked(text):
            previous = ""
            continue
        for clause in re.split(r"[。！？!?\n]", re.sub(r"“[^”]*”|「[^」]*」", "", text)):
            if _POSSIBILITY.search(clause):
                continue
            if row.get("role") == "assistant":
                if value and value in previous:
                    for match in _REACTION.finditer(clause):
                        cues.add(("reaction", match["fact"]))
            elif row.get("role") == "user":
                if not re.search(r"(?:^|[，,])我(?!的?朋友|的?室友|的?同学|听说)", clause):
                    continue
                if (row.get("ts") or 0) >= session_start:
                    for match in _CURRENT_EVENT.finditer(clause):
                        cues.add(("event", match.group()))
                if value and value in clause:
                    for name, pattern in (("repetition", _REPEATED), ("document", _DOCUMENT)):
                        for match in pattern.finditer(clause):
                            cues.add((name, match.group()))
        previous = text if row.get("role") == "user" else ""
    return tuple(sorted(cues))


def _unsupported_episode(slot, value, text, evidence):
    # The existence of a fact does not prove a conversation about it, or an event today.
    for sentence in re.split(r"[。！!？?\n]", text):
        if _POSSIBILITY.search(sentence):
            continue
        reaction = _REACTION.search(sentence)
        if reaction and _RETELLING.search(sentence) and ("reaction", reaction["fact"]) not in evidence:
            return True
        for name, pattern in (("event", _CURRENT_EVENT), ("repetition", _REPEATED), ("document", _DOCUMENT)):
            if any((name, m.group()) not in evidence for m in pattern.finditer(sentence)):
                return True
        if slot in ("job", "school") and _CHANGE.search(sentence):
            return True
    if slot == "pet" and value != CHARACTER_PET:
        opening = text.split(value, 1)[0]
        if CHARACTER_PET in opening and not re.search(r"我家|我这|我养|我的|不是", opening):
            return True
    return False


def violation(target, reply, evidence=(), *, question=""):
    if not target or not reply.strip():
        return None
    slot, value, clue = target
    if CHECK_EPISODES and slot == "dislike" and _reversed_preference(question, reply):
        return "reversed_preference"
    if CHECK_EPISODES and _unsupported_episode(slot, value, reply, evidence):
        return "recall_episode"
    linked = _mentions(value, reply)
    if clue:
        if _CLAIM.search(reply):
            return "recall_source"
        if not linked or not _CONFIRM.search(reply):
            return "recall_missing"
        if (slot == "job" and re.search(r"想当|想成为|将来想|以后想", reply)
                or slot == "pet" and re.search(r"想养|要养|打算养|准备养|养不养", reply)):
            return "recall_source"
    elif not linked and _UNKNOWN.search(reply):
        return "recall_missing"
    return None


def recovery(target):
    slot, value, clue = target
    if slot == "dislike" and value.startswith(("不吃", "不喝", "不喜欢", "不爱")):
        return ("我不太确定，你" + value + "吗？") if clue else ("你" + value + "。")
    if clue:
        return f"我不太确定，{_SLOTS[slot]}{value}吗？"
    return f"{_SLOTS[slot]}{value}。"
