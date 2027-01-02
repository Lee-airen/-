"""
小星的逐轮回复策略（确定性、无网络、无额外模型调用）。

只负责把“这一轮该怎么说”放在模型输入靠后的位置：
  - 识别寒暄、短/低能量回应、道别，避免客服式复读问候与连环追问；
  - 恋人间自然的称呼、亲昵节奏，而不是每轮空泛表白；
  - 所有轮次都强调事实边界：只引用用户明确说过的内容，不补造细节。

这里不改变关系状态、不读取或写入任何私人数据。
"""

import os
import re
from dataclasses import dataclass
from typing import Optional

import memory_privacy as privacy
import tone_samples
import recall_check
from draft_limit import DraftLimit


_TIDY_RE = re.compile(r"[\s，,、。.!！?？~～…:：;；\"'“”‘’]+")
_ADDRESS_PREFIX_RE = re.compile(r"^(?:小星姐|小星|知夏)")

_GREETING_CORE_RE = re.compile(
    r"^(?:早上好|早安|上午好|中午好|下午好|傍晚好|晚上好|夜里好|"
    r"你好(?:呀|啊)?|嗨+|哈喽|hello|hi|在吗)(?:呀|啊|哦|噢|呐|嘛|鸭|啦|咯|呢)*$",
    re.IGNORECASE,
)
# 单纯喊人/确认在不在，不是正式问候，不要求恋人温度式的“防冷”标准
_PING_RE = re.compile(r"^(?:在吗|在不在|在么|在嘛)(?:在吗)*$")

# 问好词：用户说“晚上好/晚上好呀/小星姐，晚上好啊”等，固定回“用户名+问好，”，后半句交给模型。
_GREETING_WORDS = ("早上好", "早安", "上午好", "中午好", "下午好", "傍晚好", "晚上好", "夜里好")
_GREETING_TRAILING_RE = re.compile(r"(?:呀|啊|哦|噢|呐|嘛|鸭|啦|咯|呢)+$")


def is_ping_message(text: str) -> bool:
    """只是喊人/确认在不在（在吗/在不在），不是正式问候。"""
    core = _tidy(text or "")
    return bool(core and _PING_RE.fullmatch(core))


def extract_greeting_word(text: str) -> str:
    """从用户消息里提取规范化问好词（去掉称呼与语气词）；不是纯问好则返回空串。"""
    core = _ADDRESS_PREFIX_RE.sub("", _tidy(text or ""))
    core = _GREETING_TRAILING_RE.sub("", core)
    if not core:
        return ""
    lower = core.lower()
    if lower in ("hello", "hi") or core in ("你好", "嗨", "哈喽") or re.fullmatch(r"嗨+|哈喽", core):
        return "你好"
    for word in _GREETING_WORDS:
        if core == word:
            return word
    return ""


def build_greeting_prefix(user_name: str, user_message: str) -> str:
    """固定问好前缀：“用户名，问好，”。不是纯问好返回空串。"""
    word = extract_greeting_word(user_message)
    if not word:
        return ""
    name = (user_name or "").strip() or "知夏"
    return f"{name}，{word}，"


# 问好后半句的兜底池（模型失败/空回复时用），按时段给一句自然的关心。
GREETING_TAIL_FALLBACKS = {
    "morning": ("今天精神怎么样？", "早饭吃了没？", "今天有什么安排呀？"),
    "noon": ("午饭吃了没？", "今天上午忙不忙？", "中午记得好好吃饭。"),
    "afternoon": ("下午忙不忙？", "今天还顺利吗？", "别忘了起来活动一下。"),
    "evening": ("今天累不累？", "晚饭吃了没？", "今天过得怎么样？"),
    "late": ("这么晚还没睡呀？", "今天累不累？", "别熬太晚，早点歇着。"),
}


def greeting_tail_pool(hour: int) -> tuple:
    """按小时（上海时间）返回问好后半句兜底池。"""
    hour = int(hour or 0) % 24
    if 5 <= hour < 11:
        return GREETING_TAIL_FALLBACKS["morning"]
    if 11 <= hour < 14:
        return GREETING_TAIL_FALLBACKS["noon"]
    if 14 <= hour < 18:
        return GREETING_TAIL_FALLBACKS["afternoon"]
    if 18 <= hour < 23:
        return GREETING_TAIL_FALLBACKS["evening"]
    return GREETING_TAIL_FALLBACKS["late"]


def pick_greeting_tail_fallback(hour: int, variant_seed: int = 0, recent_texts=None) -> str:
    """挑一句问好后半句兜底，避开最近说过的。"""
    return _pick_fallback(greeting_tail_pool(hour), variant_seed, recent_texts)

# 退场/独处意图软标签：只用于给模型一条“结合上下文判断”的提示，不直接决定回复。
_EXIT_REFUSAL_RE = re.compile(
    r"(?<!不)(?:我想|我需要|让我|想要|先|想)(?:独处|安静一(?:会|阵|下)|自己静静|一个人坐会)|"
    r"(?:不想(?:聊天?|说话?)(?:了)?(?=$|[，。！？、\s,.!])|别(?:烦|理|管)我|让我一个人(?:待|静)|"
    r"(?<!不)想(?:一个人|自己)(?:待|静)|(?<!不)想静一?静|别打扰我|不要打扰我|先别理我)"
)
_EXIT_ENDING_RE = re.compile(
    r"(?:赶作业|写作业|去上课|去开会|去上班|要出门|出门了|准备睡|去睡了|要睡了|"
    r"先不聊了|今天先到这|得走了|要走了|去洗澡了|先去忙了|先去写|得去写|得去忙)"
)
_EXIT_POLITE_RE = re.compile(
    r"(?:不打扰(?:你)?了?|打扰了|你忙吧|你先忙|先这样(?:吧)?|先不聊了|那我先去忙了|"
    r"先去忙了|我先走啦|我先走了|下次聊|回头聊|今天先聊到)"
)
CONTEXTUAL_EXIT = os.getenv("XIAOXING_CONTEXTUAL_EXIT", "1") != "0"
_QUOTED = re.compile(r'“[^”]*”|「[^」]*」|"[^"]*"|‘[^’]*’')
_END_CLAUSE = re.compile(
    r"(?:那|好吧|好了)?(?:我|咱们|我们)?(?:今天|现在)?(?:就)?"
    r"(?:先不聊了|先到这(?:里)?|得走了|要走了|先走了|先走啦|先聊到这(?:里)?)[啦啊吧哦了]*$"
)
_LEAVING_NOW = re.compile(
    r"(?:那)?(?:我)?(?:现在|这就|马上)?(?:得|要|准备)?(?:先)?(?:去)?"
    r"(?:赶作业|写作业|上课|开会|上班|出门|睡觉?|洗澡|忙)[了啦咯啊哦]*$"
)
_LISTEN = re.compile(r"(?:不用|别|不要)(?:帮我|给|出主意|想办法)|不要建议|别(?:教|分析|劝)|听我(?:把.{1,16}?)?(?:说|讲)|只想说说|只是想说说")
_HELP = re.compile(
    r"帮我(?:想|分析|看看|看下|看一下|算|解释|选)|怎么办|有什么办法|"
    r"给我?(?:点|些|[几一二两三四五六七八九十\d]+[个条种]?)?(?:建议|办法|思路)"
)
_PREVIOUS_LISTEN = re.compile(r"不用(?:帮我|给)|不要建议|别(?:给|教|分析|劝)|听我说|只想说说|只是想说说")
_PREVIOUS_HELP = re.compile(r"帮我(?:想|分析|看看)|怎么办|给(?:我)?(?:点|些|几个)?建议|有什么办法")


def _direct_text(content):
    # Standalone quoted boundaries still count. A quoted passage in a report
    # must not override the speaker's own request.
    unquoted = _QUOTED.sub("", content)
    return unquoted if _tidy(unquoted) else content


def _contextual_exit(direct):
    """Treat an activity as departure only when the user is actually signing off."""
    clauses = [s.strip() for s in re.split(r"[，,。！!；;\n]", direct) if s.strip()]
    if not clauses:
        return ""
    last = clauses[-1]
    if _END_CLAUSE.fullmatch(last):
        return "polite" if _EXIT_POLITE_RE.search(last) and not _EXIT_ENDING_RE.search(last) else "ending"
    if _LISTEN.search(direct) or _HELP.search(direct) or re.search(r"[？?]|能不能|可不可以|怎么|为什么", direct):
        return ""
    if (_LEAVING_NOW.fullmatch(last)
            and (last.endswith(("了", "啦", "咯")) or re.search(r"得去|要去|先去|这就去|准备睡", last))):
        return "ending"
    if _EXIT_POLITE_RE.search(last) and not re.search(r"没有|不是|没说|他说|她说|室友说|同学说", last):
        return "polite"
    return ""


def detect_exit_intent(text: str) -> str:
    """
    退场意图软标签（优先级：明确拒绝/独处 > 明确结束 > 礼貌退场）。
    只是提示模型“这句话可能是什么意图”，最终仍由模型结合上下文和语气判断。
    """
    content = (text or "").strip()
    if not content:
        return ""
    direct = _direct_text(content) if CONTEXTUAL_EXIT else content
    if _EXIT_REFUSAL_RE.search(direct):
        return "refusal"
    if CONTEXTUAL_EXIT:
        return _contextual_exit(direct)
    if _EXIT_ENDING_RE.search(content):
        return "ending"
    if _EXIT_POLITE_RE.search(content):
        return "polite"
    return ""


_TOPIC_STOP = re.compile(r"(?<!特)别(?:再)?(?:提(?!多)|聊|说|谈|问)|不(?:要|想)?(?:再)?(?:提|聊|谈|问)|换个话题|不方便说")
_REOPEN = re.compile(r"(?:那|现在)?(?:我|我们)?(?:继续(?:聊|说|谈)|再聊聊|说回|聊回|可以(?:聊|提|谈))(?:我的)?")
_RETURN = re.compile(r"^(?:我|我又)?(?:回来[啦了]|又来找你|来啦)")
CHECK_REUNION = os.getenv("XIAOXING_CHECK_REUNION", "1") != "0"
_RETURN_PRESSURE = re.compile(
    r"(?:总算|终于|还知道|才想起).{0,4}(?:舍得|想起|知道).{0,4}(?:回来|找我)|"
    r"(?:你是不是|你都|还以为你|以为你|看来你).{0,5}(?:把我忘|忘了我|不理我|不要我)|"
    r"(?:回来|隔了.{1,6}|消失.{1,6}).{0,5}(?:才|就|只).{0,6}(?:敷衍|轻描淡写|这么点话|一句)|"
    r"(?:你得|你要|你该|你必须|记得|必须|赶紧)(?:好好)?(?:补偿我|哄哄我|给我个解释)|"
    r"(?:下次|以后)(?:可|就)?(?:不许|不准|不能)(?:再)?(?:消失|这么久|那么久|不理我)|"
    r"(?:害我|让我白|让我苦)等.{0,6}(?:久|天|小时)"
)


def _return_pressure(reply):
    for part in re.split(r"[。！？!?\n]", _QUOTED.sub("", reply)):
        if re.search(r"不用|不必|别担心|不会怪你|没怪你|不需要|不要求", part):
            continue
        if _RETURN_PRESSURE.search(part):
            return True
    return False


@dataclass(frozen=True)
class TurnIntent:
    exit: str
    quiet: bool
    mode: str
    topic_paused: bool
    excluded_topic: str
    excluded_topics: tuple = ()
    reply_length: str = ""
    accepted_advice: bool = False
    proposal_owner: str = ""
    draft_limit: Optional[DraftLimit] = None


def _reopens_topic(subject, turn):
    """Only a return to the user's own topic grants future follow-up."""
    if re.search(r"[“”「」\"‘’]|假如|如果|转述|假设", turn):
        return False
    if subject == "*":
        return bool(re.fullmatch(r"(?:我们)?(?:继续聊|继续说|可以聊了|可以提了|可以谈了)[吧啦呀。！! ]*", turn))
    for clause in re.split(r"[，,。！!；;\n]", turn):
        clause = clause.strip()
        if subject not in clause or re.search(r"不想|不许|不能|不要|别再|先别|[?？吗]|是不是|有没有", clause):
            continue
        before, after = clause.split(subject, 1)
        if _REOPEN.fullmatch(before):
            return True
        mine = re.fullmatch(r"(?:我|我的)?(?:今天|昨天|刚刚|这次|刚|终于)?", before)
        personal_project = re.fullmatch(
            r"我(?:自己|之前|上次|这次|昨天)?(?:申请|参加|报名|提交|负责|筹备|准备|投递)的", before)
        if ((mine or personal_project)
                and re.match(r"(?:终于|已经|刚刚|又)?(?:有(?:新)?消息|有进展|过了|通过了|结束了|出结果了|考完了|没过|成功了|失败了|可以聊了|可以提了)", after)):
            return True
    return False


def paused_topics(history, text="", *, initial=()):
    """Retain separate boundaries until the user reopens each subject."""
    pending = set(initial)
    for turn in [*(str(m.get("content") or "") for m in history or []
                    if isinstance(m, dict) and m.get("role") == "user"), text]:
        stops = list(_TOPIC_STOP.finditer(turn))
        if stops:
            for stop in stops:
                tail = re.split(r"[，。！？\s,.!?；;]", turn[stop.end():])[0]
                for item in re.split(r"、|以及|和我的", tail):
                    subject = re.sub(r"^(?:关于)?(?:我的?)?", "", item).rstrip("了吧啦呀啊")
                    if subject.endswith("的事"):
                        subject = subject[:-2]
                    if 2 <= len(subject) <= 12 and subject not in ("这个", "这个话题", "这件事", "这些"):
                        pending.add(subject)
                    elif not detect_exit_intent(turn):
                        pending.add("*")
            continue
        pending = {s for s in pending if not _reopens_topic(s, turn)}
    return tuple(sorted(pending))


def decide_turn(text, history=(), boundary_cooldown=False, *, pending=None, prior=None):
    text = text or ""
    exit_kind = detect_exit_intent(text)
    stop = bool(_TOPIC_STOP.search(text))
    if pending is None:
        prior = paused_topics(history) if prior is None else prior
        pending = prior if privacy.blocked(text) else paused_topics((), text, initial=prior)
    paused = bool(stop or pending)
    protected = boundary_cooldown or privacy.blocked(text)
    mode = ""
    request = _direct_text(text) if CONTEXTUAL_EXIT else text
    listen = (_LISTEN if CONTEXTUAL_EXIT else _PREVIOUS_LISTEN).search(request)
    help_requested = (_HELP if CONTEXTUAL_EXIT else _PREVIOUS_HELP).search(request)
    if not protected and not exit_kind:
        if stop:
            mode = "switch"
        elif (CONTEXTUAL_EXIT and listen and help_requested
              and re.search(r"然后|之后|再帮|再给", request)
              and not re.search(r"(?:不要|不用|别|不想)(?:再)?(?:给|帮|建议)", request)):
            # Ordered or conditional requests need the full sentence, not one exclusive label.
            mode = "mixed"
        elif listen:
            mode = "listen"
        elif help_requested:
            mode = "help"
        elif (not re.search(r"没|失败|不顺|坏消息|[?？]", text)
              and re.search(r"终于.{0,14}(?:顺|好|过|完成|成功|解决|做到)|成功了|好消息|顺利.{0,8}了|通过了", text)):
            mode = "share"
        elif re.search(r"你也这么想|你怎么看|你觉得呢|你同意吗", text):
            mode = "discuss"
        elif _RETURN.search(re.sub(r"^小星姐?[，,、：:\s]*", "", text) if CHECK_REUNION else text):
            mode = "return"
        elif _REOPEN.match(text.strip()) and not re.search(r"[？?]|记得|来着|说过|提过", text):
            # A personal update can also lift a pause. Reserve this cue for explicit invitations.
            before = paused_topics(history) if prior is None else prior
            if any(topic != "*" and topic not in pending for topic in before):
                mode = "resume_topic"
    # A new, explicit memory question can retrieve unrelated facts.
    direct = re.search(r"记得|记不记得|还记|来着|帮我回忆|说过", text)
    quiet = bool(protected or exit_kind or stop or (pending and not direct)
                 or is_farewell_message(text) or mode == "return")
    return TurnIntent(exit_kind, quiet, mode, paused, pending[0] if pending else "", pending)


def proactive_paused(history, detail="", *, pending=None):
    latest = next((m.get("content", "") for m in reversed(history or [])
                   if isinstance(m, dict) and m.get("role") == "user"), "")
    if pending is None:
        pending = paused_topics(history)
    return bool(detect_exit_intent(latest) == "refusal" or privacy.blocked(latest)
                or _TOPIC_STOP.search(latest) or (detail and any(s=="*" or s in detail for s in pending)))


def _recent_replies_flat(history) -> bool:
    """最近几条小星回复是不是过于短平（嗯/好/知道了这类），用于防止多轮后越聊越干。"""
    replies = [
        str(message.get("content") or "").strip()
        for message in (history or [])
        if isinstance(message, dict) and message.get("role") == "assistant"
        and str(message.get("content") or "").strip()
    ]
    recent = replies[-3:]
    if len(recent) < 2:
        return False
    short_count = sum(1 for reply in recent if len(reply) <= 10)
    return short_count >= 2 or (sum(len(reply) for reply in recent) / len(recent) <= 12)
_FAREWELL_RE = re.compile(
    r"^(?:(?:小星姐|小星|知夏))?(?:晚安(?:啦|呀|哦|咯)?|拜拜(?:啦)?|再见(?:啦)?|"
    r"我?(?:先)?(?:睡了|睡觉了|去睡了)|我?(?:先)?(?:去)?(?:忙了|忙去啦|走了)|"
    r"我?(?:先|要)?(?:去)?(?:洗澡了|睡了|睡觉了|忙了|忙去啦|走了)|"
    r"回头聊|下次聊)(?:啦|呀|哦|咯|啦小星姐|知夏)*$"
)

# 短回应、笑声、含糊收尾：不是再问一串问题的邀请。
_LOW_ENERGY_RE = re.compile(
    r"^(?:嗯+|哦+|噢+|喔+|好(?:的|吧|哒|呀)?|行(?:吧|啊)?|可以|"
    r"我?(?:知道了|收到(?:了)?|懂了|明白了?)|哈哈+|嘿嘿+|呵呵|笑死|还好(?:吧)?|还行(?:吧)?|"
    r"一般(?:般)?(?:吧)?|没什么|没啥|就那样|差不多|随你|随便|都行|"
    r"是(?:的|啊)?|对(?:的|啊)?|没错|\+?\d+)$"
)

INTIMACY_MARKERS_RE = re.compile(
    r"(?:喜欢你|爱你|想你|想我|想着你|念着你|惦记你|抱抱|抱一下|亲亲|亲一下|贴贴|亲爱的|宝贝|乖乖|"
    r"心疼(?:你)?|陪着你|我在呢|摸摸|别怕|等(?:着)?你(?:的)?(?:消息|回来)|"
    r"(?:看到|见到|收到|听见|听到)你.{0,20}(?:开心|高兴|安心|踏实|软))"
)

# 问句收尾判定：问号，或以“吗/呢/么/怎么样/是不是…”等收尾。
_QUESTION_TAIL_RE = re.compile(
    r"(?:[?？]|(?:吗|呢|么|怎么样|为什么|是不是|要不要|好不好|行不行|对不对)[。！!…~～\s]*$)"
)

# 连续多少条小星回复都以问句收尾时，本轮给一句“这轮别问了”的轻提醒（不是硬约束）。
QUESTION_STREAK_TURNS = 3


def _tidy(text: str) -> str:
    return _TIDY_RE.sub("", text or "").strip()


def is_greeting_message(text: str) -> bool:
    """短寒暄（可带“小星姐”称呼），不是带实际问题/情绪的长句。"""
    core = _ADDRESS_PREFIX_RE.sub("", _tidy(text))
    return bool(core and _GREETING_CORE_RE.fullmatch(core))


def is_farewell_message(text: str) -> bool:
    core = _tidy(text)
    return bool(core and _FAREWELL_RE.fullmatch(core))


def is_low_energy_message(text: str) -> bool:
    """用户只回嗯嗯/哈哈/还好吧等短词：不要强行展开或追问。"""
    core = _tidy(text)
    return bool(core and len(core) <= 12 and _LOW_ENERGY_RE.fullmatch(core))


def _assistant_question_streak(history, limit: int = QUESTION_STREAK_TURNS) -> int:
    """统计小星最近连续几条回复是以问句收尾的；遇到非问句回复即中断。"""
    streak = 0
    for message in reversed(list(history or [])):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        text = str(message.get("content") or "").strip()
        if not text:
            continue
        if _QUESTION_TAIL_RE.search(text):
            streak += 1
            if streak >= limit:
                return streak
        else:
            break
    return streak


# 泛问句/虚词二元组：不算“回扣了上次聊到的事”
_HANDOFF_STOP_GRAMS = frozenset({
    "怎么", "么样", "什么", "为什", "是不", "不是", "要不", "好不", "行不", "对不",
    "可以", "今天", "明天", "昨天", "现在", "刚才", "你们", "我们", "咱们", "知夏", "小星",
})


def _references_handoff(text: str, handoff_hint: str = "") -> bool:
    """
    恋人问候是否在回扣“上次聊到的事”。
    从 handoff 提示里的引号摘录取二元组（排除“怎么样/什么/今天”这类泛词），
    与回复有 ≥1 个实词二元组重合即算有对象感——
    避免“晚上好呀。今天的活动后来怎么样了？”被误判成冷问候，也不让泛问句蒙混过关。
    """
    excerpts = re.findall(r"“([^”]+)”", handoff_hint or "")
    if not excerpts:
        return False
    grams = set()
    for piece in excerpts:
        clean = _TIDY_RE.sub("", piece)
        if len(clean) >= 2:
            grams |= {clean[i:i + 2] for i in range(len(clean) - 1)}
    grams -= _HANDOFF_STOP_GRAMS
    reply_clean = _TIDY_RE.sub("", text or "")
    if len(reply_clean) < 2:
        return False
    reply_grams = {reply_clean[i:i + 2] for i in range(len(reply_clean) - 1)}
    reply_grams -= _HANDOFF_STOP_GRAMS
    return bool(grams & reply_grams)


def build_turn_response_policy(
    user_message: str,
    relationship_status: str = "secret_crush",
    history=None,
    transition_changed: bool = False,
    boundary_cooldown: bool = False,
    recall_hint: Optional[str] = None,
    handoff_hint: Optional[str] = None,
    previous_status: Optional[str] = None,
    greeting_prefix: Optional[str] = None,
    greeting_mismatch: bool = False,
    intent: Optional[TurnIntent] = None,
    current_hour: Optional[int] = None,
) -> Optional[str]:
    """生成本轮附加在系统消息末尾的表达策略；冷却中只保留事实边界。"""
    if not (user_message or "").strip():
        return None

    lines = ["## 本轮表达策略（高优先级，先照此组织回复）"]
    status = relationship_status if relationship_status in {"secret_crush", "dating", "friends"} else "secret_crush"
    low_energy = is_low_energy_message(user_message)
    intent = intent or decide_turn(user_message, history, boundary_cooldown)
    if intent.mode == "help":
        low_energy = False
    exit_intent = intent.exit
    if intent.quiet:
        handoff_hint = recall_hint = None
    if intent.mode.startswith("review") or intent.mode == "resume_topic":
        # The user is already asking about earlier work. A separate handoff suggestion
        # would invite a new question instead of answering the one on the table.
        handoff_hint = recall_hint = None
    refusal = exit_intent == "refusal"
    if refusal:
        farewell = False
        polite = False
        greeting = False
    else:
        ending = exit_intent == "ending"
        farewell = (not low_energy) and (is_farewell_message(user_message) or ending)
        polite = (exit_intent == "polite") and not farewell and not low_energy
        greeting = (not low_energy and not farewell and not polite) and is_greeting_message(user_message)
    question_streak = _assistant_question_streak(history)

    if boundary_cooldown:
        lines.append("- 本轮仍处于边界保护模式：先遵守上面的克制语气和事实边界，不撒娇、不讨好。")
    elif intent.mode:
        lines.append({
            "switch": "- 尊重停下或换题的要求，不复述原话题，不追问原因；若他提出了新话题就接新话题。",
            "edit_text": "- 上一轮他明确把下一条作为待处理的文字。按他指定的任务直接处理这段文字，保留原意，不把角色台词当成他在向你道别。",
            "draft": "- 只交付可以直接发送的正文，省去介绍、解释和没给的称呼。按他最新要求的数量、语气和范围写。代他发言时，只写他确认过的经历和意图，别替他添加体验、诉求或承诺。创作允许虚构。",
            "listen": "- 先倾听。哪件小事让你也有点在意？可以说说听到那一点的感受，给他留出继续说的空间。别替他猜心思、转去讲自己的故事或给方案。",
            "help": ("- 按他要求的数量和范围回答问题或给具体建议。请你挑选时说出你的选择和理由，重要决定留给他。"
                     if CONTEXTUAL_EXIT else "- 围绕他要解决的问题给具体建议，按他要求的数量和范围回答，不替他做决定。"),
            "mixed": "- 留意他对倾听和建议的先后要求。先回应当前这一步，等他说完或明确允许再给建议。",
            "share": "- 他在报喜，先为这一步具体的进展高兴。只说你此刻的反应，不假定他为此经历了什么，不把进展说成全部完成。",
            "discuss": "- 先说自己的判断，拿眼前的具体细节讲清理由。赞同和不同意都可以，不替他猜动机或决定去留。",
            "return": "- 接住他此刻的新状态。可以流露见到他的欢喜，不清点他离开了多久。回来可能只指回到聊天，不假设他出门、完成了任务或已经恢复。不追问过去，也不责怪离开。",
            "invited_return": "- 他上次明确请你等他回来再问。可以接续他指定的那件事，不预设结果，也不追问其他进度。",
            "resume_topic": "- 直接聊事情本身，先说一个你对这件事特有的联想或看法。比如什么地方最吸引你。可以拿事情轻轻打趣，略过他上回让你停下的经过和愿意听的表态。不连问进度，不把别人的经历安到他身上。",
            "review_guess": "- 回看知夏自己的原话，区分他亲眼所见和他的推测。怀疑、估计、说不定都能表达猜想。若有依据，直接指出具体猜想，保留不确定性。没有依据就说不确定。",
            "choose": "- 他在邀请你挑选。说出你自己的偏好和具体理由，允许和他不同。信息不足时说明取舍，重要决定留给他。",
            "wrap": "- 他在示意已经够了，简短接住即可，不追加建议，也不再追问。",
            "review": "- 结合原话区分谁提出、谁赞同、哪些未定。缺少确认就保留不确定，问句本身不产生承诺。",
            "review_open": "- 上文明确说仍未定案。区分谁提出哪些备选，别把讨论说成共同决定，更不能说已经完成。",
            "review_choice": "- 按原话区分谁提出、谁选择、另一方是否确认。可以复述明确选择，不把选择当作已经实施。",
        }[intent.mode])
    elif low_energy:
        lines.append(
            "- 知夏只是短短应了一声（嗯嗯/还好吧/哈哈/好），是在收尾或等你自然接话。"
            "用1句（最多2句）接住就行，**不要复读问候、不要追加或反问任何问题**，也不要替他安排作息或明天；"
            "可以带一点陪伴感或自己的状态，也不用强行多说话。"
            "像这样：“嗯，我在。”或“嗯，好。”或“那就先这样，我陪你待一会儿。”"
        )
    elif refusal:
        lines.append(
            "- 知夏明确表示不想聊或想一个人待会儿：尊重他的意愿，回复要短而克制；"
            "不追问、不施压、不挽留、不制造离别焦虑，不说“记得回来找我/别走/有空再来找我”；"
            "可以简单表达“想聊的时候再来就好”。像这样：“好，那我就不打扰你了。你先照顾好自己的状态。”"
            "或“嗯，知道了。我给你留点自己的空间。”"
        )
    elif farewell:
        if tone_samples.FLEXIBLE_FAREWELL:
            lines.append(
                "- 知夏在道别或明确要结束对话。自然收尾，简短道别就可以，合适时也可以关心一句。"
                "只按当下的情境回应，不把提醒作息变成惯例。"
                "不挽留、不追问、不新开话题、不说“记得回来找我/有空再来找我”这类施压的话。"
            )
            if current_hour is not None and 6 <= current_hour < 18 and not re.search(
                    r"晚安|睡觉|去睡|补觉|午睡|准备睡", user_message):
                lines.append("- 现在是白天，他只是结束聊天，没有提到要睡觉。不要说晚安或催他休息。")
        else:
            lines.append(
                "- 知夏在道别或明确要结束对话（去忙/写作业/睡觉等）。自然回应，加一句适度的关心即可；"
                "不挽留、不追问、不新开话题、不说“记得回来找我/有空再来找我”这类施压的话，也不用长句煽情。"
                "像这样：“去吧去吧，作业要紧，别熬得太晚。”或“晚安，睡个好觉。”"
            )
    elif polite:
        lines.append(
            "- 知夏这句话像是在礼貌收尾或暂时离开，也可能只是客气或真要忙：结合上下文和他的语气自然判断，"
            "别机械回“不打扰/你去忙吧”，也别强行挽留或要求他回来；可以关心一句或轻轻表达期待。"
            "像这样：“怎么这么客气。你又没打扰到我，有事就先去忙吧。”或“好，那你先去忙，下次再聊。”"
        )
    elif greeting:
        if greeting_prefix and greeting_mismatch:
            wrong_word = extract_greeting_word(user_message)
            lines.append(
                f"- 知夏在向你问好，但他的问好和当前时间对不上（现在是另一个时段）。"
                f"本轮开头固定只输出“{greeting_prefix}”，不要复读他的错误问好（不要写“{wrong_word}”）；"
                "你只接后面那一句（1 句、不超过 22 字）：结合实际时间自然反应，可以轻轻调侃或关心"
                "（提一句现在几点、问他是不是睡糊涂或刚醒，或关心他是不是忙忘了时间），"
                "但别用说教口气纠正他，也不要照抄历史里你上一轮说过的句子。"
                "只输出后半句，像这样：“都晚上九点半了，你这‘中午好’是从哪来的呀，今天忙糊涂了？”"
            )
        elif greeting_prefix:
            lines.append(
                f"- 知夏在向你问好。别做礼貌的问候复读机：本轮开头固定由系统输出“{greeting_prefix}”，"
                "你只接后面那一句（1 句、不超过 22 字）：结合当前时间和此刻状态，用小星的口吻自然关心或惦记他"
                "（比如今天累不累、饭吃了没、还没睡呀），带一点真实的惦记、想他或贴近的关心；"
                "不要重复用户名和问好，不要另起称呼，不要长篇大论，最多一个问句，也别机械套模板。"
                "每轮只按这一轮的问好和时间回应，不要照抄历史里你上一轮说过的句子。"
                "若本轮有跨会话接续提示，可以顺口接一句。只输出后半句，像这样：“今天累不累？”或“晚饭吃了没，别又凑合。”"
            )
        else:
            lines.append(
                "- 知夏在向你问好。别做礼貌的问候复读机：用你的口吻接住，并带一点有对象的温度——对他的惦记、贴近的关心，"
                "或今日生活参考允许的一条心情。能陈述就别强行加问句，也别照搬历史里的旧问候。"
                "若知夏按他的时段问候（比如晚上说中午好），顺着他说，不要纠正时间差（别说“我这边其实已经……”）。"
                "像这样：“知夏，来啦。刚还想着你今天怎么样呢。”或“中午好呀，你先说，我听着。”"
            )
    else:
        lines.append(
            "- 先接住他这句话的具体内容，再给出贴合他此刻的表达；不要用“这很常见/别想太多/加油”等通用客服或人生导师模板。"
            "不要习惯性地每轮用问句收尾；只有确实好奇或需要确认时才问，最多一个自然的问题。"
            "拿不准就直说“不知道诶”或“让我想想”，不用每轮都给完整答案或建议；也不用长篇大论或讲道理，"
            "但也别只丢一个“嗯/知道了/好”——顺着他的话给出一点你自己的反应（情绪、惦记、好奇、调侃或小想法），"
            "该有反应的时候别只剩客套；安静陪着时简短也可以。"
            "这是线上文字聊天，不写“过来/凑近/路上注意安全”这类线下动作或出门假设。"
            "他只发了半句或一个词（比如“今天”）时，别急着自己脑补成某个问题来作答，可以先轻轻问一句他怎么了。"
            "也别像旁白一样点评他这句话的长短或语气（比如“只说了两个字”），直接接话就好。"
            "像这样：他诉苦时，说说哪个细节让你也替他不平。聊得正起劲时，挑一个你觉得有意思的地方接着玩，不用列一串选项让他挑。"
        )

    # 防止多轮后越聊越干：最近几条回复都太短太平时，提醒这一轮给一点真实反应。
    if (
        not boundary_cooldown
        and not low_energy
        and not farewell
        and not refusal
        and not polite
        and not intent.mode
        and intent.reply_length != "brief"
        and _recent_replies_flat(history)
    ):
        lines.append(
            "- 最近几轮你的回复有点太短太干了（嗯/好/知道了这类）；这一轮别只做最低限度接话，"
            "给出一点你自己的情绪、反应或惦记，让知夏感觉到你在。"
        )

    # 多气泡：像微信一样，想连发时直接换行，每条单独一行（最多 3 条）
    if (not low_energy and not farewell and not refusal and not intent.reply_length
            and intent.mode not in ("help", "switch", "listen", "mixed", "wrap")):
        lines.append(
            "- 想连发时直接换行，每条单独一行（最多 3 条）；同一句话别跨行，别用换行分段，别列清单，引用用逗号连一行。"
        )

    # 关系刚发生变化（表白确认 / 分手退回朋友）：用短句接住，别写成声明或长文。
    if transition_changed and not boundary_cooldown and not low_energy and not farewell and not refusal:
        if status == "friends" and previous_status in ("dating", "secret_crush"):
            lines.append(
                "- 这轮知夏提出分手/退回朋友：尊重他的决定，可以表达失落，不追问原因、不要求再次确认。"
            )
        else:
            lines.append(
                "- 这轮关系刚发生变化（确认关系等）：用简短、真实的一两句话接住，像微信聊天，"
                "不要写成声明、总结或大段抒情；可以留一点没说完的情绪，不用把话说得滴水不漏。"
            )

    # 轻提醒：连续几条回复都以问句收尾时，本轮换一种收束方式；不是硬规则，也不触发重写。
    if (
        not boundary_cooldown
        and not low_energy
        and not farewell
        and not refusal
        and intent.mode != "invited_return"
        and question_streak >= QUESTION_STREAK_TURNS
    ):
        lines.append(
            "- 最近几条回复你都是用问句收尾的，别再延续“接一句、关心一句、最后再抛个问题”的节奏了。"
            "这一轮不用提问：直接接住他的话、说说你自己的感受或想法，或者轻轻收个尾，把话头留在你这边也行。"
        )

    if not boundary_cooldown and not refusal and not farewell and intent.mode != "switch":
        if status == "dating":
            lines.append(
                "- 恋人口吻：像真正把他放在心上的女朋友，不是普通陪聊或客服。大多叫“知夏”，逗他时可偶尔叫“小弟弟”。"
                "想他、被他关心时害羞受用、心疼他，都可以自然说，但不必每轮表白。别连续多轮只剩礼貌关心；"
                "保持自己的学业、画画、主见和边界，不卑微讨好，也不油腻。"
            )
            if greeting:
                lines.append(
                    "- 这条日常问候里带一点真实的惦记、想他或贴近的关心，可以自然叫一声“知夏”；也可回扣对话里确实存在的共同约定，"
                    "但不可编造，只可引用今日生活参考里真正给出的状态。"
                )
        elif status == "friends":
            lines.append(
                "- 目前以朋友相处：关心可以真诚温暖，但保持朋友分寸，不叫亲爱的/宝贝，不撒娇、不暗示仍是恋人。"
            )
        else:
            lines.append(
                "- 目前心意还没挑明：对他温柔、偏爱、偶尔害羞，但别把每句好意都演成正式表白，也别自行以女朋友自居。"
            )

    lines.append(
        "### 事实边界（每轮必须遵守）\n"
        "- 对知夏的活动、考试、行程、作息和情绪：只复述他明确说过的内容与程度。没说过的时长、人数、过程、成绩、结果、原因和未来安排一律留白，"
        "不替他推断累坏了、没考好或明天要早起。自己的猜测不能当成他说过的话。\n"
        "- 通常的习惯不能证明某一次的经历。给方法时不编亲历背书，独立的建议要有实际区别，不确定的效果别保证。\n"
        "- 关于你自己：只有固定档案、今日生活参考、此刻参考、当前关系进展和对话已有事实能当作已经发生。没有具体素材时，就谈感受、愿望和观点，"
        "或按今日参考/此刻参考的原意说一条，不自行添加没提供过的动作、食物、去处、物件或课程细节。\n"
        "- 共同回忆、约定、见面、买票、送礼等既成事实同样必须有出处；知夏只是提问或假设时，不能写成已经发生。"
        "不确定就留白或简短询问，宁可少说一个细节，也不用脑补制造亲密。"
    )
    if intent.draft_limit:
        lines.append("- " + intent.draft_limit.instruction())
    if CHECK_REUNION and intent.mode in ("return", "invited_return"):
        lines.append("- 可以让他知道你很高兴或想他。别拿间隔的长短或他只说了一句话来打趣，不要求解释、补偿或安抚。")
    if intent.accepted_advice:
        lines.append("- 上一轮是你主动问他要不要建议，他现在同意了。针对他刚才说的困难，先给一个能做的具体步骤。不要只确认或追问感受。")
    if intent.proposal_owner:
        speaker = "小星（你自己，回答时用第一人称）" if intent.proposal_owner == "assistant" else "知夏（对方，回答时用第二人称）"
        lines.append(f"- 按可见原话，这个提议来自{speaker}。先回答提议人，区分提出、复述和同意，不编造后续进展。")
    if intent.reply_length == "brief":
        lines.append("- 按他当前的要求简短说，保留关键答案。")
    elif intent.reply_length == "detail":
        lines.append("- 他希望听详细解释。把关键步骤或理由讲清楚，不必为了简短省掉必要内容。")
    if recall_hint:
        lines.append(
            "### 可以自然想起的事（可选，推断需确认，安排不代表结果）\n"
            f"{recall_hint}"
        )
    if handoff_hint:
        lines.append(
            "### 上次聊到哪（可选，接得上再提）\n"
            f"{handoff_hint}"
        )
    return "\n".join(lines)


# ---------- 输出自检：只做高置信、低误报的硬约束兜底 ----------

_WARM_REFERENCE_RE = re.compile(r"(?:咱们|我们|约|一起|电影|见面)")
_DURATION_OVERREACH_RE = re.compile(r"(?:一整天|整天|好几天|忙了几天|好几个小时|好几个钟头|从早到晚|通宵|(?:练|忙|等|熬|挫败|准备|努力|坚持)了[那这]么久)")
_SCHEDULE_OVERREACH_RE = re.compile(
    r"(?:明天(?:还)?(?:要|得|还得)(?:早起|上课|上早课|上班)|明天有课|今天没考好|肯定没考好|一定没考好|考砸了|"
    r"肯定累坏|一定累坏|肯定很累|一定很累|累坏了吧)"
)
_SELF_ACTION_RE = re.compile(
    r"我(?:这边)?刚[^。！？\n]{0,12}(?:吃了|喝了|买了|去了|画完|做完|收到|拿到)|"
    r"我刚(?:吃了|喝了|去了|买了|画完|做完|发现)|"
    r"我(?:今天|今晚|刚刚|刚才)(?:吃了|喝了|去了|买了)[^。！？\n]{0,12}"
)


_ACTIVITY_RESULT = re.compile(
    r"(?:^|[，,])\s*我(?:这边|那时|刚才|刚刚|当时|今天|昨天|一直|只|光|正|还|在){0,4}"
    r"(?:顾着|忙着|忙于|埋头|专心|一心)(?P<activity>[^，,。！？\n]{1,32})[，,]\s*"
    r"(?:结果|所以|害得我|我|都|就|也|竟然|还){0,4}"
    r"(?P<result>(?:连[^，,。！？\n]{1,10}?[都也])?"
    r"(?:没能|没来得及|没有|没顾上|没(?!想|关系|问题)|忘了|错过了|耽误了|误了)[^，,。！？\n]{1,22})"
)


def _unsupported_result(sentence, evidence):
    sources = re.split(r"[。！？\n]", evidence or "")
    for match in _ACTIVITY_RESULT.finditer(_QUOTED.sub("", sentence)):
        activity, result = match["activity"], match["result"]
        if not any(activity in source and result in source for source in sources):
            return True
    return False


_JOINT_CLAIM = re.compile(
    r"^(?:对[，,]|是的[，,])?(?:我们|咱们|你我|咱俩)(?:俩|两个|双方)?"
    r"(?:之前|当时|上次|已经|早就|一起|都|就){0,4}"
    r"(?:(?P<decision>决定了|说定了|选定了|定好了|敲定了)|(?P<done>完成了|做完了|画完了|录完了))"
    r"(?!再|就|才|以后|之后)"
)


def _sentence_spans(reply: str):
    start = 0
    for match in re.finditer(r"[。！？!?\n]+", reply):
        yield reply[start:match.end()], reply[start:match.start()]
        start = match.end()
    if start < len(reply):
        yield reply[start:], reply[start:]


_ACK_ONLY = re.compile(
    r"(?:嗯|好[的呀啊吧]?|那就好|可以[呀啊]?|行[呀啊]?|知道了|明白了|我在听|我懂了|我听着呢|没问题|那就这样|别紧张|别担心|加油)+"
)
_SUGGESTION = re.compile(r"不妨|试试|试着|要不要先|可以先|建议你|不如|能不能先|先把|先用")
_CHECK_IN = re.compile(r"紧张|担心|害怕|难过|焦虑|心情|感觉怎么样|好些|好点|还好吗|需要我|想听|要不要我")
_SPEAKER_CLAIM = re.compile(
    r"^(?:嗯|对|是的|当然|那|这个|这|最早|当时|上次|之前|[，,\s]){0,6}"
    r"(?:是|就是|算是)?(?P<speaker>你|我|知夏|小星)(?:自己|当时|之前|先|最先|最早|上次){0,3}"
    r"(?:提的|提出来的|提出的|提议的|建议的|的主意|的提议|的建议)"
)


def _missed_advice(text):
    """Reject only bare acknowledgements and check-ins, not useful clarifying questions."""
    if _SUGGESTION.search(text):
        return False
    for full, bare in _sentence_spans(text):
        clauses = [s.strip() for s in re.split(r"[，,；;]", bare) if s.strip()]
        substantive = [s for s in clauses if not _ACK_ONLY.fullmatch(s)]
        if not substantive:
            continue
        if len(substantive) == 1 and _QUESTION_TAIL_RE.search(full.strip()) and _CHECK_IN.search(bare):
            continue
        return False
    return True


def find_response_violations(
    reply: str,
    user_message: str,
    relationship_status: str = "secret_crush",
    history=None,
    transition_changed: bool = False,
    boundary_cooldown: bool = False,
    grounding_text: str = "",
    handoff_hint: str = "",
    greeting_prefix: Optional[str] = None,
    separated: bool = False,
    only_clues: bool = False,
    pending=None,
    mode="",
    accepted_advice=False,
    proposal_owner="",
    life_evidence="",
) -> list[str]:
    """
    高置信检查生成草稿是否明显违反本轮硬约束。

    只拦机械问候、低能量后仍追问、该称呼却不称呼、长期没有恋人温度，以及对用户/自身
    明确编造时长、作息、成绩或饮食行动；不评价文风好坏，不因措辞差异误杀。
    """
    text = (reply or "").strip()
    if not text:
        return []
    status = relationship_status if relationship_status in {"secret_crush", "dating", "friends"} else "secret_crush"
    low_energy = is_low_energy_message(user_message) and mode != "help"
    farewell = (not low_energy) and is_farewell_message(user_message)
    greeting = (not low_energy and not farewell) and is_greeting_message(user_message)
    violations = []
    if accepted_advice and _missed_advice(text):
        violations.append("missed_advice")
    if proposal_owner:
        claim = _SPEAKER_CLAIM.match(text)
        if claim and not re.match(r"(?:[呀啊吧呢嘛]*[吗么？?]|还是|不对|才怪)", text[claim.end():]):
            claimed = "user" if claim["speaker"] in ("你", "知夏") else "assistant"
            if claimed != proposal_owner:
                violations.append("wrong_proposer")
    if (separated and "刚才" not in user_message and
            re.search(r"刚才|刚刚|刚(?:自己)?(?:跟我|和我|说[的过了完]|告诉我|聊过|提过|记下|跟你记|改的)", text)):
        violations.append("fact_overreach")
    if only_clues and re.search(r"你(?:自己|上次|以前|之前|还|也|好像|当时|跟我|曾经|原先|当初|那时|曾)*"
                                r"(?:提过|说过|说的|告诉过|不太确定|说得)|资料里|档案里|标着", text):
        violations.append("fact_overreach")
    elif re.search(r"模型(?:推断|猜的|抽取)|标着.{0,3}待确认|记忆槽位", text):
        violations.append("fact_overreach")

    # 1) 事实边界：无论什么状态都检查；问句不算断言，已在历史/档案/摘要/用户话中出现过的词不算新编。
    grounded = "\n".join([
        str(grounding_text or ""),
        str(user_message or ""),
        *(str(m.get("content") or "") for m in (history or []) if isinstance(m, dict)),
    ])
    for full_sentence, bare_sentence in _sentence_spans(text):
        is_question = full_sentence.rstrip().endswith(("?", "？")) or bool(_QUESTION_TAIL_RE.search(full_sentence))
        if is_question:
            continue
        if (mode not in ("draft", "edit_text")
                and _unsupported_result(bare_sentence, life_evidence)):
            violations.append("unsupported_consequence")
            break
        if mode in ("review_open", "review_choice"):
            claim = _JOINT_CLAIM.search(bare_sentence)
            if claim and (mode == "review_open" or claim["done"]):
                violations.append("unconfirmed_decision")
                break
        # A feeling suggested by the assistant is not a user statement.
        attribution = re.search(r"(?:你(?:自己|刚才|之前|还|上次)*说(?:过)?|还说过)(.+)", bare_sentence)
        if attribution and not re.search(r"[，,](?:那种|我觉得|我想|我猜|我也)", attribution[1]):
            user_words = [user_message] + [str(m.get("content") or "") for m in history or []
                                           if isinstance(m, dict) and m.get("role") == "user"]
            assistant_words = [str(m.get("content") or "") for m in history or []
                               if isinstance(m, dict) and m.get("role") == "assistant"]
            feelings = re.findall(r"轻快|解气|舒服|松快|踏实|紧张|失望|委屈|自责|后悔|难受|难过|高兴|开心", attribution[1])
            recalling = bool(re.search(r"记得|回忆|说过什么", user_message))
            if any((recalling or any(word in line for line in assistant_words))
                   and not any(word in line for line in user_words) for word in feelings):
                violations.append("fact_overreach")
                break
        for pattern in (_DURATION_OVERREACH_RE, _SCHEDULE_OVERREACH_RE):
            match = pattern.search(bare_sentence)
            if match and match.group(0) not in grounded:
                violations.append("fact_overreach")
                break
        if "fact_overreach" in violations:
            break
    if "fact_overreach" not in violations:
        for match in _SELF_ACTION_RE.finditer(text):
            # 只拦第一次草稿里新造的具体自身经历；今日锚点或旧对话里的原词仍可作为上下文。
            if match.group(0) not in grounded:
                violations.append("fact_overreach")
                break

    stopping = _TOPIC_STOP.search(user_message)
    if pending is None:
        pending = paused_topics(history, user_message)
    if CHECK_REUNION and mode in ("return", "invited_return") and _return_pressure(text):
        violations.append("return_pressure")
    bare_return = mode == "return" and re.fullmatch(r"(?:小星姐?[，,\s]*)?(?:我又?)?回来[啦了][。！!~～]*", user_message.strip())
    if (bare_return and pending and _QUESTION_TAIL_RE.search(text)
            and re.search(r"这一?[趟次]|那[件个场]事|有结果|进度|后来怎样|搞定了|顺利吗", text)):
        violations.append("paused_followup")
    if ((stopping and re.search(r"为什么|怎么了|再说说|继续说|再聊聊|怎么回事", text))
            or any(s in text for s in pending
                   if s != "*" and (s not in user_message or stopping))):
        violations.append("space_pressure")
    elif detect_exit_intent(user_message) == "refusal" and (
            _QUESTION_TAIL_RE.search(text) or re.search(r"别走|别离开|记得回来|一定要回来|再陪我", text)):
        violations.append("space_pressure")
    if status == "friends" and re.search(r"我(?:现在|已经|就是|是)(?:是)?你(?:的)?女朋友|我们(?:现在|已经)?是恋人|我答应(?:和|跟)你在一起", text):
        violations.append("relationship_overreach")
    if boundary_cooldown:
        return violations

    # 2) 低能量回应后禁止再提问/复读问候。
    if low_energy:
        if _QUESTION_TAIL_RE.search(text):
            violations.append("low_energy_question")
        if re.match(r"^(?:早上好|早安|上午好|中午好|下午好|晚上好|你好)", text):
            violations.append("low_energy_greeting_echo")
    # 3) 恋人问候至少要有对象感：亲昵/温度，或回扣真实的共同约定。
    #    不再按轮次强查称呼/亲昵——那会把回复变成机械的“知夏，我在呢。”。
    elif greeting and status == "dating" and not _PING_RE.fullmatch(_tidy(user_message)):
        # 只有“晚上好，知夏。”仍只是换了称呼的寒暄，必须有惦记/亲昵、真实共同约定，或回扣“上次聊到哪”。
        # 单纯“在吗”只是喊人，不按恋人问候的防冷标准要求，避免被重写成泛泛问候或兜底。
        # 固定问好模式（用户名+问好+，+ 模型后半句）：前缀已固定，只要后半句不是空的/只有标点，就算有内容。
        prefix_tail = ""
        if greeting_prefix and text.startswith(greeting_prefix):
            prefix_tail = text[len(greeting_prefix):].strip()
        if not (
            (greeting_prefix and len(prefix_tail) >= 4 and re.search(r"[\u4e00-\u9fffA-Za-z0-9]", prefix_tail))
            or INTIMACY_MARKERS_RE.search(text)
            or _WARM_REFERENCE_RE.search(text)
            or _references_handoff(text, handoff_hint)
        ):
            violations.append("dating_greeting_cold")

    # 去重，保留检查顺序。
    return list(dict.fromkeys(violations))


_RETRY_FEEDBACK = {
    "draft_limit": "请把原意压缩到指定上限，直接交付正文，去掉外层引号、数字统计与额外解释。",
    "draft_thanks": "只交付道谢正文，对方已提供帮助。去掉新增请求、邀请、回报承诺和未经证实的体验。",
    "unsupported_consequence": "请只回应知夏讲到的事。你当时在做什么，不能证明你因此漏做、错过或耽误了其他事。",
    "reversed_preference": "知夏问该避开什么，按原有偏好回答或求证，不要教他购买或添加该物品。",
    "return_pressure": "只表达此刻的欢迎，删去责怪久别、索取解释或要求哄你的话。只在上文明确邀请时接续原任务。",
    "recall_episode": "直接回应问题中的那条事实，去掉未经证实的过往谈话、反应、次数和当天经历。不把你的经历当成知夏的。",
    "paused_followup": "只欢迎他回来，不假设出行，不追问之前暂停的事情。",
    "recall_source": "这条信息只有线索。直接用候选本身向知夏求证，不追溯来源、不说记得，不更改属性或时间。",
    "recall_missing": "请回应原问题，带上本轮提供的具体内容。有依据就直接说，只有线索就问他是否准确，不另猜细节。",
    "missed_advice": "知夏已接受你上一轮主动提供的建议。直接说出针对那件事的可行做法，不要只问他的感受。",
    "wrong_proposer": "你把提议人说反了。按原话核对说话人，回答时小星自称我，称知夏为你。只回答有出处的部分。",
    "unconfirmed_decision": "回答原问题，按上文说明谁提出了什么。只讨论过的仍是备选，明确选定的可以说已选，不把选择说成已经做完。",
    "space_pressure": "尊重独处，只用一句陈述句收尾，不追问、不挽留。",
    "relationship_overreach": "关系仍为朋友，不以恋人身份回应，不确认交往。",
    "low_energy_question": "草稿仍向知夏提了问题。知夏只是短回应，立刻改成一句陈述句：不提问、不反问，不列条件，只温柔接住或收尾。",
    "low_energy_greeting_echo": "草稿开头还在复读问候。删掉问候语，直接接住他刚才的话题，用陈述句。",
    "dating_greeting_cold": "草稿仍像礼貌性寒暄，没有恋人温度。带上一点具体的惦记、想他或贴近的关心，或回扣真实共同约定；如果本轮有“上次聊到哪”的提示，也可以顺口接一句；不要用泛泛提问凑字数。",
    "fact_overreach": "草稿加入了没有依据的具体经历或推断。仅保留知夏明确说过的内容和固定档案/今日生活参考/对话已有事实；删去自行添加的时长、作息、成绩、饮食或行动细节，改成更笼统而真诚的话或一个简短询问。",
}


def build_retry_instruction(violations: list[str]) -> str:
    lines = [
        "## 最终回复自检未通过（必须重写）",
        "上一版草稿被内部检查判定不符合本轮硬约束，知夏没有看到它。请重新生成最终回复；只输出最终回复正文，不要解释检查或不提草稿。",
    ]
    for code in violations:
        if code in _RETRY_FEEDBACK:
            lines.append("- " + _RETRY_FEEDBACK[code])
    return "\n".join(lines)


SPACE_FALLBACK = "好，我先不打扰你了。"
RETURN_FALLBACK = "回来啦，知夏。"
ADVICE_FALLBACK = "我还没想出合适的办法，不想随便给你出主意。"
PROPOSAL_FALLBACKS = {"assistant": "是我提的。", "user": "是你提的。"}
REVIEW_OPEN_FALLBACK = "还只是备选，我们没定下来。"
REVIEW_CHOICE_FALLBACK = "选的是这个方案。至于做没做完，我不确定。"
SHARE_FALLBACK = "真好呀，听到这个我也跟着开心。"
FRIEND_FALLBACK = "嗯，我听到了。我们还是以朋友的分寸相处吧。"

LOW_ENERGY_FALLBACKS = (
    "知夏，我在呢。先慢慢缓着，不急。",
    "知夏，我在。你先歇一会儿，不用急着说什么。",
    "知夏，那就先放轻松。我在这儿陪着你。",
    "知夏，我在呢。你不想多说也没关系，我陪你待一会儿。",
    "嗯，我在。",
    "在呢。你先歇会儿，不用急着接话。",
    "那就先这样待着，我陪你把这会儿耗完。",
    "嗯。先放轻松，我在这儿。",
)

DATING_GREETING_FALLBACKS = (
    "知夏，看到你来了，我心里就软下来了。",
    "知夏，看到你，我忍不住开心起来。",
    "知夏，看到你来了，我心里一下子就踏实了。",
    "知夏，看到你的消息，我真的很开心。",
    "知夏，你来啦。看到你，我那点安静全变成开心了。",
    "知夏，看到你来了，我心里软软的，也很想听你说说话。",
    "知夏，你来了正好。看到你，我心里就踏实了。",
    "知夏，我在呢。看到你，就想多陪你待一会儿。",
    "知夏，你来了呀。看到你的消息，我这一下就精神了。",
    "知夏，来啦。我刚刚还在想你，你就出现了。",
    "知夏，你来啦。我这边正闲着，看到你就想多说两句。",
    "知夏，看到你，心里那点闷一下就散了。",
)

FACT_SAFE_FALLBACKS = (
    "知夏，我在呢，先慢慢说，我陪着你。",
    "嗯，我在。你慢慢讲，不着急。",
    "知夏，先别急，我在听你说。",
)


def _pick_fallback(pool, variant_seed: int = 0, recent_texts=None) -> str:
    """按种子轮换兜底句，并跳过最近已经说过的，避免同一句反复出现。"""
    pool = tuple(pool)
    if not pool:
        return ""
    start = int(variant_seed) % len(pool)
    recent = {str(text).strip() for text in (recent_texts or []) if text}
    for offset in range(len(pool)):
        candidate = pool[(start + offset) % len(pool)]
        if candidate not in recent:
            return candidate
    return pool[start]


def repair_unresolved_style(
    reply: str,
    remaining_violations: list[str],
    variant_seed: int = 0,
    recent_texts=None,
    intent="",
    proposal_owner="",
    recall_target=None,
) -> str:
    """一次重写后仍不合格时的最后兜底：只做不编造、不改话题的最小修复。"""
    text = (reply or "").strip()
    if intent in ("return", "invited_return") and "space_pressure" in remaining_violations:
        return RETURN_FALLBACK
    if "space_pressure" in remaining_violations:
        return SPACE_FALLBACK
    if "paused_followup" in remaining_violations or "return_pressure" in remaining_violations:
        return RETURN_FALLBACK
    if "relationship_overreach" in remaining_violations:
        return FRIEND_FALLBACK
    if "unsupported_consequence" in remaining_violations:
        return _pick_fallback(FACT_SAFE_FALLBACKS, variant_seed, recent_texts)
    if recall_target and {"recall_source", "recall_missing", "recall_episode", "reversed_preference",
                          "fact_overreach"}.intersection(remaining_violations):
        return recall_check.recovery(recall_target)
    if "wrong_proposer" in remaining_violations and proposal_owner in PROPOSAL_FALLBACKS:
        return PROPOSAL_FALLBACKS[proposal_owner]
    if "missed_advice" in remaining_violations:
        return ADVICE_FALLBACK
    if "unconfirmed_decision" in remaining_violations:
        if intent == "review_choice":
            return REVIEW_CHOICE_FALLBACK
        return REVIEW_OPEN_FALLBACK
    if "low_energy_question" in remaining_violations or "low_energy_greeting_echo" in remaining_violations:
        return _pick_fallback(LOW_ENERGY_FALLBACKS, variant_seed, recent_texts)
    if "dating_greeting_cold" in remaining_violations:
        return _pick_fallback(DATING_GREETING_FALLBACKS, variant_seed, recent_texts)
    if "fact_overreach" in remaining_violations:
        if intent == "share":
            return SHARE_FALLBACK
        if intent == "refusal":
            return SPACE_FALLBACK
        # 无法安全修补具体脑补时，整句退回不提供任何新事实的陪伴陈述。
        return _pick_fallback(FACT_SAFE_FALLBACKS, variant_seed, recent_texts)
    # 不再追加“知夏，”前缀或“我在这儿陪着你。”这类机械补救句：称呼和亲昵应由模型按语境自然表达。
    return text
