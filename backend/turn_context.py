"""Read-only cues from eligible conversation turns. No event or preference writes."""
import os
import re
from dataclasses import replace

import memory_privacy as privacy
from draft_limit import parse_limit, thank_you_limit


FOLLOWUPS = os.getenv("XIAOXING_FOLLOWUPS", "1") != "0"
DISCUSSION = os.getenv("XIAOXING_DISCUSSION", "1") != "0"
LENGTH = os.getenv("XIAOXING_REPLY_LENGTH", "1") != "0"
CHECK_ADVICE = os.getenv("XIAOXING_CHECK_ADVICE", "1") != "0"
CHECK_PROPOSALS = os.getenv("XIAOXING_CHECK_PROPOSALS", "1") != "0"
REQUEST_SCOPE = os.getenv("XIAOXING_REQUEST_SCOPE", "1") != "0"
_NEXT_TEXT = re.compile(r"(?:下一|接下来|下面|等下|待会)[句条段行]?[^。！？\n]{0,18}(?:台词|对白|原文|原句|文案|句子|文本|稿子)")
_EDIT_TASK = re.compile(r"改写|帮我改|润色|翻译|换个说法|改成|改得|改一下")
_DELIVERABLE = re.compile(
    r"(?:帮我|请你|能不能|麻烦你|给.{1,16})(?:.{0,18})"
    r"(?:[取起]个?(?:名字?|标题)|想.{0,5}(?:名字|标题|文案|标语)|"
    r"[写拟].{0,6}(?:文案|标题|标语|开头|开场白|结尾|题词|短信|留言|回信|消息)|[写拟]一?句(?:吧|话|[。！？!?]|$))"
)
_REVISION = re.compile(r"^(?:再(?:委婉|简短|随意|短|亲切|自然|正式|客气|简单|轻松|口语化)一?(?:点|些)|改成|换成|带点.{0,12}(?:玩笑|幽默|语气)|只用一句|压缩到|语气.{0,6}点)")

_OFFER = re.compile(
    r"(?:可以|能不能|要不要|想不想|需要|愿意).{0,7}(?:给|说|听|分享|提|讲).{0,7}"
    r"(?:建议|办法|思路|想法|方案).{0,5}[吗呢?？]|"
    r"(?:我给你|想听我).{0,8}(?:建议|办法|想法).{0,3}(?:好不好|可以吗|行吗)"
)
_REVERSED_OFFER = re.compile(r"给我|帮我|(?:^|[，。！？])你(?:能|可以|愿意).{0,3}(?:提|说|讲|分享)|我能听听")
_INVITE = re.compile(
    r"(?:^|[，,。！!])\s*(?:等我|我|等我下次)回来(?:时|后|以后|了)?[，,]?"
    r"(?:记得|请|再|就|可以|你){0,5}问(?:问)?我"
)
_CHOICE = re.compile(r"二选一|选哪个|挑一个|帮我选|你来(?:定|选|挑)|交给你选|由你决定|[^我你他她，,。]还是.{1,15}[?？]")
_LISTEN = re.compile(r"听我(?:说|讲)|只想(?:吐槽|倾诉|说说|有人听)|不用(?:分析|给建议)|别(?:分析|给建议)")
_REVIEW = re.compile(r"定了|定下|决定了|敲定|说定|选定|拍板|达成一致|商量好|最后选|谁提(?:的|出)|谁的主意")
_REFERENCE = re.compile(
    r"(?:那|所以|这样|这|这个|这件事|刚才|上次|之前|我们|咱们|到底|算|就|已经|真的|是|不是|还|没|有|也|真){0,8}"
    r"(?:定了|定下来了|决定了|敲定了|说定了|选定了|拍板了|达成一致了|商量好了)"
    r"(?:吗|么|吧|没有|对吗)?[?？。]*$"
)
_OPEN = re.compile(r"还没(?:有)?(?:定|决定|选|敲定)|先不(?:定|选|决定)|只是(?:个)?备选|还在考虑")
_CHOSEN = re.compile(r"就按.{1,16}定了|就这么定了|我决定用|我选定了|我们(?:已经)?(?:定下|选定|决定了)")
_SCOPE = re.compile(r"接下来|这次聊天|这段对话|这会儿|今天(?:都|先)")
_BRIEF = re.compile(r"简短(?:点|一点|些|说)|简要(?:点|说)|长话短说|说短点|用一句话")
_DETAIL = re.compile(r"详细(?:点|一点|些|说|讲|解释)|讲细|说细|展开(?:讲|说)|多讲一点")
_QUOTE = re.compile(r'“[^”]*”|「[^」]*」|"[^"]*"|‘[^’]*’')
_OWNER_QUESTION = re.compile(
    r"^(?:上次|之前|当时)?(.{3,36}?)(?:这件事|这个(?:建议|主意|想法|方案))?[，,]?"
    r"是?谁(?:先|最早|最先)?(?:提(?:出|出来)?的|的主意)[啊呀呢吗？?。]*$"
)
_OWNER_FIRST = re.compile(r"^(?:上次|之前|当时)?(?:是)?谁(?:先|最早|最先)?(?:提议|建议)(.{3,36}?)(?:的)?[啊呀呢吗？?。]*$")
_PROPOSED = re.compile(r"^(?:那|不然|要不)?我(?:倒|更|想)?(?:提议|建议|提个建议|的提议是|的建议是)[，,:：]?(.+)$")


def _topic_key(text):
    return re.sub(r"\s+|一(?:个|位|名|场|次|张|幅|盏)", "", text)


def proposal_owner(question, history):
    """Only a unique, direct first-person proposal supports an attribution."""
    match = _OWNER_QUESTION.fullmatch(question) or _OWNER_FIRST.fullmatch(question)
    if not match:
        return ""
    topic = _topic_key(match[1])
    if len(topic) < 3:
        return ""
    proposer = ""
    for row in history:
        role = row.get("role")
        if role not in ("user", "assistant") or row.get("source") in ("fallback", "proactive"):
            continue
        for clause in re.split(r"[。！!；;\n]", row["content"]):
            key = _topic_key(clause)
            if topic not in key:
                continue
            if re.search(r"[?？吗]|假如|如果|也许|可能|并非|没说|不是|不如说", key) or _QUOTE.search(key):
                return ""
            proposal = _PROPOSED.fullmatch(key)
            if proposal and proposal[1].rstrip("吧呀啊") == topic:
                if proposer and proposer != role:
                    return ""
                proposer = role
            elif not proposer or re.search(r"提议|建议|主意|提的|提出", key):
                return ""
    return proposer
_STYLE = re.compile(
    r"(?:简短|简洁|简要|详细|细致|精简|简明|长一点|短一点)(?:点|一点|些)?的?"
    r"(?:回复|回答|答复|讲解|解释|说明|回应)|"
    r"(?:回复|回答|答复|讲解|解释|说话|回应)(?:得|能|要|再|尽量|都)?"
    r"(?:简短|简洁|详细|简明|长|短)(?:些|一点|点)?"
)
_STYLE_PREFIX = re.compile(
    r"^(?:今天|这次|现在|接下来|这次聊天|以后|平时)?(?:我)?(?:比较|更|只)?"
    r"(?:喜欢|偏好|希望|想要|不喜欢|讨厌|请)?(?:你|小星)?(?:都|尽量)?"
)


def is_reply_style(clause):
    """A request about the shape of a reply isn't a hobby or a scheduled event."""
    body = _STYLE_PREFIX.sub("", (clause or "").strip(" ，。!?！？,."), count=1)
    return bool(_STYLE.fullmatch(body) or _BRIEF.fullmatch(body) or _DETAIL.fullmatch(body))


def has_reply_style(text):
    return any(is_reply_style(c) for c in re.split(r"[，,。.!！?？；;\n]+", text or ""))


def _length(text, session):
    for row in [None, *reversed(session)]:
        if row is not None and row["role"] != "user":
            continue
        words = text if row is None else _QUOTE.sub("", row["content"])
        if row is not None and not _SCOPE.search(words):
            continue
        if re.search(r"不用再.{0,4}(?:简短|详细)|取消.{0,6}要求|恢复正常|随意就好", words):
            return ""
        if re.search(r"不要|不用|别|如果|假如|他说|她说", words):
            continue
        brief = bool(_BRIEF.search(words))
        detail = bool(_DETAIL.search(words))
        for clause in re.split(r"[，,。.!！?？；;\n]+", words):
            if is_reply_style(clause):
                detail |= bool(re.search(r"详细|细致|长一点|长点", clause))
                brief |= bool(re.search(r"简短|简洁|简要|精简|简明|短一点|短点", clause))
        if brief or detail:
            return "" if brief == detail else ("brief" if brief else "detail")
    return ""


def contextualize(intent, text, history, session_start, cooldown):
    """Use only the adjacent exchange for permission. Longer scope requires explicit wording."""
    if cooldown or privacy.blocked(text) or intent.exit == "refusal" or intent.topic_paused:
        return intent
    direct = _QUOTE.sub("", text).strip()
    session = [row for row in history if (row.get("ts") or 0) >= session_start]
    if intent.exit:
        if REQUEST_SCOPE and len(session) >= 2 and session[-2]["role"] == "user" and session[-1]["role"] == "assistant":
            instruction = _QUOTE.sub("", session[-2]["content"])
            if (_NEXT_TEXT.search(instruction) and _EDIT_TASK.search(instruction)
                    and not re.search(r"不用|不要|取消|别改|不改|算了|不发了", instruction + direct)):
                # Preserve quiet memory selection. Only the response to this line changes.
                return replace(intent, exit="", mode="edit_text")
        return intent
    if LENGTH and not intent.quiet:
        intent = replace(intent, reply_length=_length(direct, session))
    if REQUEST_SCOPE and intent.mode in ("", "help", "draft"):
        limit = parse_limit(direct)
        if limit:
            return replace(intent, mode="draft", draft_limit=thank_you_limit(direct, limit), reply_length="")
    revision = (len(session) >= 2 and session[-2]["role"] == "user" and session[-1]["role"] == "assistant"
                and _REVISION.search(direct)
                and _DELIVERABLE.search(_QUOTE.sub("", session[-2]["content"])))
    if (REQUEST_SCOPE and intent.mode in ("", "help") and (_DELIVERABLE.search(direct) or revision)
            and not re.search(r"先别|不要|不用|不需要|别帮|别写|不想|有人说|他说|她说", direct)):
        request = session[-2]["content"] + " " + direct if revision else direct
        return replace(intent, mode="draft", draft_limit=thank_you_limit(request))
    if intent.mode not in ("", "return", "discuss"):
        return intent
    if (DISCUSSION and not intent.mode and re.search(r"哪(?:个|句|件|些|部分|一[句件个]).{0,8}我(?:当时|之前|昨天|自己|瞎|乱|的)*(?:猜的|推测的|猜测的|假设的|猜想|推测|假设)", direct)):
        return replace(intent, mode="review_guess")
    if FOLLOWUPS and re.search(r"我(?:该|应该|要)?(?:怎么|如何)选|你会选哪|帮我挑一个|你来选", direct):
        return replace(intent, mode="choose")
    if FOLLOWUPS and re.search(r"你自己的(?:看法|意见|想法)|你真的觉得|你会怎么想", direct):
        return replace(intent, mode="discuss")
    if len(history) < 2 or [r.get("role") for r in history[-2:]] != ["user", "assistant"]:
        return intent
    user, assistant = history[-2:]
    previous = _QUOTE.sub("", user["content"])
    if not previous.strip() or re.search(r"假如|如果|转述|他说|她说", previous):
        return intent
    if DISCUSSION and (_REVIEW.search(direct) or _OWNER_FIRST.fullmatch(direct)) and re.search(r"[?？]|吗|没有$|到底", direct):
        if CHECK_PROPOSALS and (owner := proposal_owner(direct, history)):
            return replace(intent, mode="review", proposal_owner=owner)
        mode = "review"
        if _REFERENCE.fullmatch(direct) and not re.search(r"[?？]|吗|是不是|没说|不是说|不代表", previous):
            opened, chosen = bool(_OPEN.search(previous)), bool(_CHOSEN.search(previous))
            if opened and not chosen:
                mode = "review_open"
            elif chosen and not opened and not re.search(r"完成了|做完了|画完了|录完了", previous):
                mode = "review_choice"
        return replace(intent, mode=mode)
    if not FOLLOWUPS:
        return intent
    if intent.mode == "return" and re.fullmatch(r"我又?回来[啦了][。！!~～]*", direct):
        if _INVITE.search(previous) and not re.search(r"不|别|没|取消|算了|[?？]", previous):
            return replace(intent, mode="invited_return")
        return intent
    if len(session) < 2:
        return intent
    if re.fullmatch(r"(?:可以|行|好|够)(?:了|啊|呀|吧)?[。！!]*", direct):
        offer = _QUOTE.sub("", assistant["content"])
        if (not direct.startswith("够") and _OFFER.search(offer)
                and not _REVERSED_OFFER.search(offer)
                and not re.search(r"不想|别给|不要建议|不用给|不要给|先别", previous)):
            return replace(intent, mode="help", accepted_advice=CHECK_ADVICE)
        if direct.startswith(("够", "可以了")) and re.search(r"建议|办法|不妨|试试|可以先|第一[条步]|接下来", offer):
            return replace(intent, mode="wrap")
    if re.fullmatch(r"(?:那|所以)?你(?:说|觉得|看|怎么想|怎么看)(?:呢|呀|啊)?[?？。]*", direct):
        if _LISTEN.search(previous):
            return replace(intent, mode="listen")
        if _CHOICE.search(previous):
            return replace(intent, mode="choose")
        return replace(intent, mode="discuss")
    return intent
