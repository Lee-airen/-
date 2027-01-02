"""
长期记忆管理模块

两层结构：
  1. 结构化事实层（FactStore）—— JSON 原子写入，永远可用，重启不丢
  2. Mem0 语义层（可选）—— 默认关闭；显式开启且装了依赖才启用

设计要点：
  - mem0 延迟导入。没装 mem0ai 时模块照样能导入，不再整模块崩溃
  - 默认只使用结构化事实层，Mem0 需要 XIAOXING_ENABLE_MEM0=1 才尝试初始化
  - 事实按"槽位"存（name/age/location/hometown/job/hobby/...），同槽位新值覆盖旧值
  - v2 仅保存明确的稳定事实/持续计划，每条带来源 origin、记录时间 recorded_at 与原话 raw
  - 写入走 临时文件 + os.replace，避免中途崩溃写坏文件
"""

import json
import memory_privacy as privacy
from memory_intent import question_slots
from turn_context import has_reply_style, is_reply_style
from event_store import EventStore, CLOSED, action, date_window, reported_event, transition
import os
import re
import threading
import time
import uuid
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

# ---------- mem0 可选依赖 ----------
try:
    from mem0 import Memory as _Mem0Memory
    _MEM0_AVAILABLE = True
except Exception:
    _Mem0Memory = None
    _MEM0_AVAILABLE = False


# ---------- 槽位定义 ----------

MEMORY_STORE_VERSION = 2

# 记忆来源：用户原话 / 用户回答追问后的补记 / 系统自动维护 / 旧版迁移 / 小模型补记。
ORIGIN_USER_MESSAGE = "user_message"
ORIGIN_USER_REPLY = "user_reply"
ORIGIN_SYSTEM_AUTO = "system_auto"
ORIGIN_LEGACY = "legacy"
ORIGIN_LLM = "llm_extract"
ORIGIN_EDIT = "user_edit"

SLOT_LABELS = {
    "name": "名字",
    "age": "年龄",
    "location": "现居地",
    "birthday": "生日",
    "hometown": "老家",
    "school": "学校专业",
    "job": "工作",
    "hobby": "喜好",
    "dislike": "不喜欢",
    "goal": "计划",
    "pet": "宠物",
    "family": "亲友",
    "recent_event": "近期事件",
    "agreement": "约定",
    "year": "年份",
    "other": "信息",
}

# 属性类事实：单值槽位由最新陈述覆盖；多值槽位允许并存多条。
SINGLE_VALUE_SLOTS = frozenset({"name", "age", "birthday", "location", "hometown", "school", "job", "year"})
MULTI_VALUE_SLOTS = frozenset({"hobby", "dislike", "goal", "pet", "family", "recent_event", "agreement"})
# 带时效的槽位：到期后自动从检索和面板中消失，不再占用上下文。
EXPIRING_SLOTS = frozenset({"recent_event", "agreement"})
EDITABLE_SLOTS = (SINGLE_VALUE_SLOTS | MULTI_VALUE_SLOTS) - EXPIRING_SLOTS - {"year"}


def _edit_version(fact):
    if (fact["slot"] not in EDITABLE_SLOTS or fact.get("expires_at") is not None
            or fact.get("origin") == ORIGIN_SYSTEM_AUTO):
        return None
    return privacy.digest(json.dumps(
        [fact["id"], fact["slot"], fact["value"], float(fact["ts"]), fact.get("origin"), fact.get("raw")],
        ensure_ascii=False))


def _valid_edit(slot, value):
    if (not value or len(value) > 64 or re.search(r"[\x00-\x1f\x7f]", value)
            or privacy.blocked(value) or not _is_usable_value(value, slot)):
        return False
    if slot == "age":
        return bool(re.fullmatch(r"[1-9][0-9]{0,2}", value)) and int(value) <= 130
    if slot == "birthday":
        match = re.fullmatch(r"(?:(\d{4})[年/-])?(\d{1,2})[月/-](\d{1,2})[日号]?", value)
        if not match:
            return False
        try:
            datetime(int(match[1] or 2000), int(match[2]), int(match[3]))
        except ValueError:
            return False
    return True


_SLOT_OPPOSITES = {"hobby": "dislike", "dislike": "hobby"}

# 顺序有讲究：dislike 必须在 hobby 前面，避免"我不喜欢跑步"被当成"喜欢跑步"。
# goal 不在这里：裸“我想……”属于即时意愿，不能直接当长期目标，由下方专用逻辑判断。
_PATTERNS = [
    ("name", re.compile(r"我(?:的名字叫|名字是|叫)\s*([^\s，,。.！!？?；;]{1,12})")),
    ("age", re.compile(r"我(?:今年|现在)?\s*(\d{1,3})\s*岁")),
    ("hometown", re.compile(r"我的?(?:老家|家乡|故乡|祖籍)(?:在|是|就是)\s*([^\s，,。.！!？?；;]{1,12})")),
    ("hometown", re.compile(r"我来自\s*([^\s，,。.！!？?；;]{1,12})")),
    ("location", re.compile(r"我的?现居地(?:是|在)\s*([^\s，,。.！!？?；;]{1,12})")),
    ("location", re.compile(r"我(?:住在|家住|现居|常住)\s*([^\s，,。.！!？?；;]{1,12})")),
    ("location", re.compile(r"我在\s*([^\s，,。.！!？?；;]{1,10}?)(?:工作|上班|读书|上学|念书|生活)")),
    ("job", re.compile(r"我(?:的工作是|的职业是|从事|是做|转行做|改行做)\s*([^\s，,。.！!？?；;]{1,16})")),
    ("job", re.compile(r"我是一名\s*([\u4e00-\u9fff]{1,12}(?:师|员|医生|护士|律师|编辑|记者|司机|木工))$")),
    # “我做”也常描述一次动作，只有职业或行业表述才自动记入资料。
    ("job", re.compile(
        r"我做\s*((?:平面|视觉|室内|工业|产品|服装|建筑|软件|前端|后端|游戏|网站|市场|新媒体|跨境|网络|汽车|自由|全职|专业)?"
        r"(?:设计|开发|研发|销售|运营|客服|财务|会计|外贸|电商|生意|翻译|教育|餐饮|"
        r"老师|医生|护士|律师|司机|程序员|工程师|设计师|编辑|记者|摄影师|行业|这行))的?$"
    )),
    ("dislike", re.compile(r"我(?:不喜欢|讨厌|受不了)\s*([^\s，,。.！!？?；;]{1,20})")),
    ("hobby", re.compile(r"我更?(?:喜欢|热爱|超爱|迷上了?|爱上了?|爱)\s*([^\s，,。.！!？?；;]{1,20})")),
    ("pet", re.compile(r"我(?:养了\s*(?:一只|只)?|有(?:一只|只))\s*([^\s，,。.！!？?；;]{1,12})")),
]

# 长期目标的严格句式：明确计划、正在准备，或带有未来时间语境的愿望。
_GOAL_PLAN_RE = re.compile(
    r"^我(?P<aux>打算|计划|规划|决心|立志|的?(?:长期)?目标是?|准备|决定|坚持)(?P<rest>[^\s，,。.！!？?；;]{1,32})$"
)
_GOAL_PROGRESS_RE = re.compile(
    r"^我在(?P<verb>准备|备考|复习|申请|找工作|求职)(?P<rest>[^\s，,。.！!？?；;]{0,22})$"
)
_GOAL_WISH_RE = re.compile(r"^我(?:想要|想|希望)(?:要)?(?P<rest>[^\s，,。.！!？?；;]{1,24})$")

# 瞬时动作/意愿：即使前面写了“打算/计划/想”，也不应当成为长期目标。
_TRANSIENT_GOAL_RE = re.compile(
    r"^(?:先|现在|马上|立刻|等会(?:儿)?|待会(?:儿)?|一会儿|今晚|今天)?(?:去)?"
    r"(?:休息|歇(?:一歇|会|一会儿)?|睡(?:觉|一觉)?|躺(?:一会)?|吃饭|喝(?:水|茶|咖啡)?|"
    r"洗澡|洗漱|上厕所|听|讲|说|问|告诉|看(?:一看|一下)?|聊|玩(?:一会)?|打(?:一会)?游戏|"
    r"出门|出去|回家|回去|忙(?:一下)?|缓一缓)(?:一下|一会(?:儿)?|一会儿|会儿|了)?$"
)
_INCOMPLETE_VALUE_ENDINGS = (
    "这样", "那样", "这么", "那么", "的", "地", "得", "和", "跟", "与", "及",
    "或者", "还是", "但是", "可是", "因为", "所以", "叫", "喊", "让", "被",
    "把", "给", "对", "向", "为", "在", "是", "有", "想", "要", "觉得", "认为",
)
_RELATIONAL_VALUE_PREFIXES = ("小星", "知夏", "人家", "对方", "被", "让")

# 检索时，query 里出现这些词就给对应槽位加权
_SLOT_QUERY_HINTS = {
    "name": ["名字", "叫什么", "称呼", "谁"],
    "age": ["年龄", "多大", "几岁", "岁"],
    "location": ["住", "现居", "现在住", "目前住", "城市", "地址"],
    "birthday": ["生日", "出生", "几月几号"],
    "hometown": ["老家", "家乡", "故乡", "祖籍", "籍贯", "哪里人", "来自"],
    "school": ["学校", "大学", "学院", "专业", "读书", "上学", "读什么"],
    "job": ["工作", "职业", "做什么", "干嘛", "上班", "实习"],
    "hobby": ["喜欢", "爱好", "兴趣", "运动", "玩", "平时"],
    "dislike": ["不喜欢", "讨厌", "受不了"],
    "goal": ["打算", "计划", "未来", "目标", "准备"],
    "pet": ["宠物", "养", "猫", "狗"],
    "family": ["家人", "妈妈", "爸爸", "父母", "朋友", "室友", "舍友", "同学"],
    "recent_event": ["最近", "明天", "后天", "下周", "周末", "考试", "面试", "安排", "近期"],
    "agreement": ["约定", "说好", "约好", "答应", "一起"],
    "year": ["年份", "今年", "哪一年", "现在", "当前", "日期", "时间", "几点"],
}

_TAIL_NOISE = "的了呀呢吧啊哦啦诶哟嘛喔"

_VALUE_STOPWORDS = frozenset({
    "你", "您", "他", "她", "它", "你们", "他们", "她们", "它们",
    "我们", "咱们", "自己", "这", "那", "这个", "那个", "这些", "那些",
    "这里", "那里", "这儿", "那儿", "什么", "谁", "哪", "哪里", "哪儿",
    "哪个", "哪些", "怎么", "怎样", "为什么", "多少", "这样", "那样",
    "大家", "别人", "有人", "我",
})

_VALUE_BLOCKED_PREFIXES = (
    "你们", "他们", "她们", "它们", "我们", "咱们", "自己",
    "你", "您", "他", "她", "它", "我",
    "这个", "那个", "这些", "那些", "这里", "那里", "这儿", "那儿",
    "什么", "哪", "谁", "怎么", "怎样", "为什么", "多少",
)

# 句子/从句边界。转折和并列连接词也作为边界，避免把两个谓宾短语粘成一个值。
_CLAUSE_SPLIT_RE = re.compile(r"(?:[，,。.!！?？；;\n]+|但是|可是|不过|然而|而且|并且)")

_CONTRAST_PREFIXES = ("但是", "可是", "不过", "然而", "而且", "并且", "但")

_CURRENT_TIME_MARKERS = ("现在", "目前", "如今", "当前", "最近")
_PAST_TIME_MARKERS = (
    "以前", "曾经", "过去", "小时候", "那时", "当时", "之前",
    "昨天", "上周", "去年", "刚才", "刚刚", "本来",
)
_FUTURE_TIME_MARKERS = (
    "以后", "将来", "未来", "明天", "下周", "下个月", "明年",
    "稍后", "等会", "待会",
)
_UNCERTAIN_MARKERS = (
    "可能", "也许", "大概", "好像", "似乎", "听说", "或许",
    "不确定", "估计", "应该",
)

_LEADING_TIME_MARKERS = tuple(sorted(
    _CURRENT_TIME_MARKERS + _PAST_TIME_MARKERS + _FUTURE_TIME_MARKERS,
    key=len,
    reverse=True,
))
_SUBJECT_FILLERS = tuple(sorted(
    _CURRENT_TIME_MARKERS
    + _PAST_TIME_MARKERS
    + _FUTURE_TIME_MARKERS
    + ("也", "还", "还是", "一直", "其实", "真的", "确实", "已经", "又",
       "很", "非常", "特别", "挺", "蛮"),
    key=len,
    reverse=True,
))
_OTHER_SUBJECT_PREFIXES = (
    "我们", "咱们", "你们", "他们", "她们", "它们",
    "你", "您", "他", "她", "它", "大家", "别人", "有人",
)

_QUESTION_TAIL_RE = re.compile(r"(?:吗|么|呢)\s*$")
_QUESTION_WORD_RE = re.compile(
    r"(?:什么|哪(?:里|儿|个|些|位)|谁|怎么|怎样|为什么|多少|"
    r"几(?:岁|点|号|天|年|月|个|只|位))"
)
_PET_MEASURE_ONLY_RE = re.compile(r"^(?:[一二两三四五六七八九十百几\d]+)?只$")


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _bigrams(text: str) -> set:
    """中文二元组集合，比单字集合更能区分语义"""
    text = re.sub(r"\s+", "", text or "")
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _clean_value(value: str) -> str:
    """
    只做单次、保守的尾部清理。

    不再循环逐字符剥离：短值（例如名字/宠物名“了了”）可能全部是语气字，
    不能为了展示好看把合法值删空或削成单字。原始整句仍保存在 raw 中。
    """
    value = (value or "").strip()
    value = value.strip(" \t\r\n，,。.！!？?；;：:")
    if len(value) >= 3 and value[-1] in _TAIL_NOISE:
        value = value[:-1].rstrip()
    return value


def _recorded_at_iso(ts: float) -> str:
    """把记忆记录时间转成带本机时区偏移的 ISO 字符串，便于溯源和界面显示。"""
    try:
        recorded = datetime.fromtimestamp(float(ts)).astimezone()
    except (ValueError, OSError, OverflowError):
        # Windows local time conversion can fail near the Unix epoch.
        from datetime import timedelta, timezone
        recorded = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=float(ts))
    return recorded.isoformat(timespec="seconds")


def _metadata(fact):
    slot = fact["slot"]
    origin = fact.get("origin", ORIGIN_LEGACY)
    source = {ORIGIN_USER_MESSAGE: "user_stated", ORIGIN_USER_REPLY: "user_stated", ORIGIN_EDIT: "user_stated",
              ORIGIN_LLM: "model_inferred", ORIGIN_SYSTEM_AUTO: "imported"}.get(origin, "unknown")
    kind = {"goal": "goal", "hobby": "preference", "dislike": "preference",
            "recent_event": "timed_event", "agreement": "agreement"}.get(slot, "stable_fact")
    if slot == "agreement" and re.search("告诉你|给你看|跟你说|和你说", fact["value"]):
        kind = "follow_up"
    return dict(value=fact["value"], fact_source=fact.get("fact_source", source),
                confidence=fact.get("confidence", "medium" if source == "unknown" else "high"),
                created_at=fact.get("created_at", fact["ts"]), updated_at=fact["ts"],
                valid_until=fact.get("expires_at"), memory_type=kind,
                status=fact.get("status", "active"), opt_out=fact.get("opt_out"))


def _format_memory(fact):
    label = SLOT_LABELS.get(fact["slot"], "信息")
    if fact.get("reference_date"):
        label += f"（{fact['reference_date']} 提及）"
    if fact["slot"] == "dislike" and fact["value"].startswith(("不吃", "不喝", "不爱", "不喜欢")):
        label = "饮食限制" if fact["value"].startswith(("不吃", "不喝")) else "个人偏好"
    return f"{label}：{fact['value']}"


def _strip_leading_prefixes(text: str, prefixes: tuple[str, ...]) -> str:
    """循环剥离开头的时间/连接词前缀，直到没有匹配。"""
    if not text:
        return text
    changed = True
    while changed:
        changed = False
        text = text.lstrip()
        for prefix in prefixes:
            if text.startswith(prefix):
                text = text[len(prefix):].lstrip()
                changed = True
                break
    return text


def _normalize_user_clause(clause: str) -> str:
    """统一成“我 + 谓语”的结构，并去掉主语后的时间/程度副词。"""
    rest = clause[1:].lstrip()
    rest = _strip_leading_prefixes(rest, _SUBJECT_FILLERS)
    return "我" + rest


def _invalid_job(slot, value):
    # 旧规则把“我做完作业了”截成“完作业”。读旧数据和写入时都过滤。
    return slot == "job" and bool(re.fullmatch(
        r"(?:(?:完|了|过了|好了|着)(?:个|一个)?.*?(?:作业|设计|功课|家务|饭|梦)|"
        r"(?:做|写|赶)?(?:作业|功课|家务|饭|梦|课程设计|毕业设计))(?:了|的|呢)?", value or ""
    ))


def _is_usable_value(value: str, slot: Optional[str] = None) -> bool:
    if _invalid_job(slot, value):
        return False
    if not value or value in _VALUE_STOPWORDS or privacy.invalid_place(slot, value):
        return False
    if value.startswith(_VALUE_BLOCKED_PREFIXES):
        return False
    if slot in {"hobby", "dislike"}:
        if is_reply_style(value):
            return False
        # “我喜欢小星姐这样叫我”“被你夸”是在表达对某人的感受，不是稳定爱好。
        if value.startswith(_RELATIONAL_VALUE_PREFIXES):
            return False
        if any(name in value for name in ("小星", "知夏", "我")):
            return False
        if re.match(r"^(?:和|跟|与|陪)(?:你|您|小星|知夏|他|她)", value):
            return False
        if value.endswith(_INCOMPLETE_VALUE_ENDINGS):
            return False
    if slot in {"school", "family", "recent_event", "agreement"}:
        if value.endswith(_INCOMPLETE_VALUE_ENDINGS):
            return False
    if slot == "goal" and not _is_durable_goal(value):
        return False
    return True


def _is_durable_goal(value: str) -> bool:
    """目标必须是可持续的计划；拒绝休息、听人讲话等即时动作或不完整残句。"""
    if not value or value in _VALUE_STOPWORDS:
        return False
    if re.search(r"今天|今晚|明[天早晚]|后天|这周|下周|(?<!每)周[一二三四五六日末]|临时|这次|一次性", value):
        return False
    if re.search(r"期末|期中|考试|答辩|面试|开会|演出|聚会|出差|交作业|去一趟", value):
        return False
    if value.startswith(("先", "现在", "马上", "立刻")):
        return False
    if value.endswith(_INCOMPLETE_VALUE_ENDINGS):
        return False
    if any(marker in value for marker in ("一下", "一会儿", "会儿", "等会", "待会")):
        return False
    # 临时吃喝玩乐/歇息不是长期目标；“打算学做饭”“计划开工作室”等仍可保存。
    if re.match(r"^(?:去)?(?:吃|喝|玩|逛|买|看|听|聊|睡|休息|歇|躺|洗|刷|打(?:一会)?游戏|开黑)", value):
        return False
    return not _TRANSIENT_GOAL_RE.fullmatch(value)


def _has_goal_signal(value):
    return bool(re.search(
        r"长期|坚持|持续|每[天周月年日]|每个|半年|[一二三四五六七八九十两\d]+个?[年月]|"
        r"^(?:系统|深入|认真)?学(?!校|院|生)|^练|掌握|精通|钻研|研究|提升|提高|养成|培养|成为|^当|从事|从业|"
        r"考研|考证|考取|考上|通过.{1,8}级|备考|读研|读博|申请.{0,8}(?:大学|留学|研究生)|求职|找工作|换工作|转行|"
        r"减重|减肥|攒钱|存钱|创业|开店|开一.{1,8}店|开工作室|完成一部|写一[本部]|出版|创作|开发|攻读",
        value))


def _match_goal(clause: str, has_future: bool) -> Optional[str]:
    """返回规范化后的长期目标；裸“我想……”仅在有未来语境时接受。"""
    match = _GOAL_PLAN_RE.fullmatch(clause)
    if match:
        aux = match.group("aux")
        rest = _clean_value(match.group("rest"))
        explicit = "目标" in aux and re.match(r"^(?:跑完|完成|取得|拿到|达到|学成|实现|攻克)", rest)
        if not _has_goal_signal(rest) and aux != "坚持" and not explicit:
            return None
        if aux in ("准备", "坚持"):
            if not _is_durable_goal(rest):
                return None
            value = _clean_value(aux + rest)
        else:
            value = rest
        return value if _is_durable_goal(value) else None

    match = _GOAL_PROGRESS_RE.fullmatch(clause)
    if match:
        verb = match.group("verb")
        rest = _clean_value(match.group("rest"))
        if verb in ("复习", "申请") and not _has_goal_signal(verb + rest):
            return None
        if rest and verb == "准备" and (not _is_durable_goal(rest) or not _has_goal_signal(rest)):
            return None
        value = _clean_value(verb + rest)
        return value if _is_durable_goal(value) else None

    if has_future:
        match = _GOAL_WISH_RE.fullmatch(clause)
        if match:
            value = _clean_value(match.group("rest"))
            return value if _is_durable_goal(value) and _has_goal_signal(value) else None
    return None


def _is_question_clause(text: str) -> bool:
    return bool(_QUESTION_TAIL_RE.search(text) or _QUESTION_WORD_RE.search(text))


def _match_clause(clause: str, has_future: bool = False) -> tuple[bool, list[tuple[str, str]]]:
    """返回 (结构上是否命中任一模式, 过滤后的有效事实)。"""
    matched = False
    results = []
    for slot, pattern in _PATTERNS:
        match = pattern.match(clause)
        if not match:
            continue
        matched = True
        value = _clean_value(match.group(1))
        if not _is_usable_value(value, slot):
            continue
        if slot == "pet" and _PET_MEASURE_ONLY_RE.fullmatch(value):
            continue
        results.append((slot, value))
    goal = _match_goal(clause, has_future=has_future)
    if goal:
        matched = True
        if _is_usable_value(goal, "goal"):
            results.append(("goal", goal))
    return matched, results


def _extract_facts(message: str, *, require_job_identity=False) -> list[tuple[str, str]]:
    """
    从一条用户消息里提取事实。

    Returns:
        [(slot, value), ...]，按消息中的出现顺序返回
    """
    if privacy.blocked(message) or re.search(r"开玩笑|台词|剧本里|假如|假设|如果我", message):
        return []
    message = privacy.authorized_text(message)
    found = []
    subject_is_user = False

    for raw_clause in _CLAUSE_SPLIT_RE.split(message or ""):
        clause = (raw_clause or "").strip()
        if not clause:
            continue

        # 转折后的第二个分句可能没有主语；先保留前一个主语的状态。
        clause = _strip_leading_prefixes(clause, _CONTRAST_PREFIXES)
        if not clause:
            continue

        has_past = any(marker in clause for marker in _PAST_TIME_MARKERS)
        has_future = any(marker in clause for marker in _FUTURE_TIME_MARKERS)
        has_uncertain = any(marker in clause for marker in _UNCERTAIN_MARKERS)

        # 现在/目前/以前/以后等可以直接放在句首；去掉后再看真正的谓语。
        clause = _strip_leading_prefixes(clause, _LEADING_TIME_MARKERS)
        clause = _strip_leading_prefixes(clause, _CONTRAST_PREFIXES)
        if not clause:
            continue

        if _is_question_clause(clause):
            subject_is_user = False
            continue

        if clause.startswith(_OTHER_SUBJECT_PREFIXES):
            subject_is_user = False
            continue

        if clause.startswith("我"):
            candidate = _normalize_user_clause(clause)
            matched, matches = _match_clause(candidate, has_future=has_future)
            if not matched:
                subject_is_user = False
                continue
            subject_is_user = True
        else:
            # 只有前一个分句的主语是用户、且本分句确实命中一个已知句式时，
            # 才继承主语；这样可支持“我叫小明，今年19岁”，又不会把
            # “小明喜欢跑步，也喜欢游泳”误记到用户头上。
            if not subject_is_user:
                continue
            clause = re.sub(r"^(?:改为|改成|换成|转而)(?=(?:更)?(?:喜欢|爱))", "", clause)
            candidate = _normalize_user_clause("我" + clause)
            matched, matches = _match_clause(candidate, has_future=has_future)
            if not matched:
                subject_is_user = False
                continue

        if has_past or has_uncertain:
            continue
        if has_future:
            matches = [(slot, value) for slot, value in matches if slot == "goal"]
        if re.search(r"明天|下周|后天|今晚|今天|稍后|等会|待会|假如|如果|假设", raw_clause):
            matches = [(slot, value) for slot, value in matches if slot != "goal"]
        if ((require_job_identity and candidate.startswith("我做"))
                or re.search(r"今晚|今天|临时|这次|帮忙|代班|偶尔", raw_clause)
                or re.search(r"[?？]", message)):
            matches = [(slot, value) for slot, value in matches if slot != "job"]
        found.extend(matches)

    return found


_ACTIVITY_VERB = r"(?:练习|练|制作|做|打|玩|画|唱|写|拍|弹|跳|吹|种|养|踢|拉|拼|织|学|骑|跑|游|读|看|捡|冲|收集|收藏)"
_STOP = re.compile(rf"^(?:我)?(?:现在|目前|已经|以后)?(?:我)?不(再)?({_ACTIVITY_VERB})(.{{2,14}}?)了?$")
_TOPIC_STOP = re.compile(rf"^(.{{2,12}}?)(?:我)?(?:已经|现在|以后)?不(再)?({_ACTIVITY_VERB})了$")


def retired_activities(message, pairs):
    """A changed activity is not evidence of dislike. Require a lasting change."""
    if not message or privacy.blocked(message) or re.search(
            r"[?？]|暂时|今天|这次|先不|最近|可能|如果|假如|假设|开玩笑|台词|别人|朋友|同事|室友|[他她你]", message):
        return []
    replacing = any(slot == "hobby" for slot, _ in pairs)
    stopped = [value for slot, value in pairs if slot == "dislike"]
    for clause in _CLAUSE_SPLIT_RE.split(message):
        direct = _STOP.fullmatch(clause.strip())
        inverted = _TOPIC_STOP.fullmatch(clause.strip())
        if direct and (replacing or direct[1] and "我" in clause):
            stopped.append(direct[2] + direct[3])
        elif inverted and (replacing or inverted[2] and "我" in clause):
            stopped.append(inverted[3] + inverted[1])
    return stopped


def activity_match(activity, value):
    if value == activity:
        return True
    # Match the full verb and object, never just a shared noun or partial word.
    if value.endswith(activity) and re.match(_ACTIVITY_VERB + r".{2,}$", activity):
        prefix = value[:-len(activity)]
        return bool(re.fullmatch(
            r"(?:每.{1,5}|平时|周末|假日|休息日|闲时|常常|经常)?(?:都|会|常|坚持)?"
            r"(?:(?:去|在|到|用).{0,6}|(?:练习|制作|调制|做).{0,2})?", prefix))
    return False


def grounded_goal(message, proposed):
    """Keep the user's scope and duration even if the extractor shortened them."""
    for slot, value in _extract_facts(message):
        if slot != "goal":
            continue
        if len(proposed) >= 2 and (proposed in value or value in proposed and proposed in message):
            return value
    return None


class MemoryManager:
    """
    记忆管理器，对外接口与旧版保持一致：
        store / retrieve / get_all_memories / delete_memory / clear_memories
    """

    MAX_FACTS_PER_USER = 200

    def __init__(self, data_dir: Optional[str] = None, enable_mem0: Optional[bool] = None):
        # None 表示读取环境变量；未显式开启时保持仅结构化事实层。
        if enable_mem0 is None:
            enable_mem0 = _env_flag("XIAOXING_ENABLE_MEM0", False)
        self._mem0_requested = bool(enable_mem0)
        self._data_dir = data_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
        os.makedirs(self._data_dir, exist_ok=True)
        self._store_path = os.path.join(self._data_dir, "memory_facts.json")
        self._lock = threading.RLock()

        # 结构化事实层：{user_id: [ {id, slot, value, raw, ts, origin, recorded_at}, ... ]}
        self._archive = {}
        self._deleted = {}
        self._epochs = {}
        self.events = EventStore()
        self.events_enabled = _env_flag("XIAOXING_ENABLE_EVENTS", True)
        self._users: dict[str, list[dict]] = {}
        self._load()

        # 语义层（可选）
        self._mem0 = None
        self._mem0_error = ""
        if self._mem0_requested:
            if _MEM0_AVAILABLE:
                self._mem0 = self._build_mem0()
            else:
                self._mem0_error = "未安装 mem0ai；请先安装 requirements-mem0.txt"

    # ---------- 初始化 ----------

    def _build_mem0(self):
        """构建 mem0 实例，失败就返回 None，不影响事实层"""
        try:
            config = {
                "vector_store": {
                    "provider": "chroma",
                    "config": {
                        "collection_name": "chatbot_memory",
                        "path": os.path.join(self._data_dir, "chroma_db"),
                    },
                },
                "llm": {
                    "provider": "openai",
                    "config": {
                        "model": "deepseek-chat",
                        "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
                        "openai_base_url": os.getenv("DEEPSEEK_BASE_URL", "").strip() or "https://api.deepseek.com",
                        "temperature": 0.1,
                    },
                },
                "embedder": {
                    "provider": "huggingface",
                    "config": {"model": "multi-qa-MiniLM-L6-cos-v1"},
                },
                "version": "v1.1",
            }
            instance = _Mem0Memory.from_config(config)
            print("[OK] Mem0 语义记忆层已启用", flush=True)
            return instance
        except Exception as e:
            self._mem0_error = str(e)
            print(f"[WARN] Mem0 初始化失败，仅使用结构化事实层: {e}", flush=True)
            return None

    # ---------- 属性 ----------

    @property
    def is_available(self) -> bool:
        """事实层永远可用，所以恒为 True"""
        return True

    @property
    def mode(self) -> str:
        """当前记忆模式：fact（仅结构化） / mem0（结构化 + 语义）"""
        return "mem0" if self._mem0 is not None else "fact"

    @property
    def mem0_installed(self) -> bool:
        """mem0ai 这个包本身装没装（与是否初始化成功是两件事）"""
        return _MEM0_AVAILABLE

    @property
    def mem0_requested(self) -> bool:
        """本次是否显式请求启用 Mem0 语义层"""
        return self._mem0_requested

    @property
    def mem0_error(self) -> str:
        """如果装了 mem0ai 但初始化失败，这里是失败原因"""
        return self._mem0_error

    # ---------- 持久化 ----------

    def _load(self):
        if not os.path.exists(self._store_path):
            return
        try:
            with open(self._store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._archive = data.get("archive", {})
            self._deleted = data.get("deleted", {})
            self.events.rows = data.get("events", {})
            users = data.get("users", {})
            if isinstance(users, dict):
                normalized = {}
                for uid, items in users.items():
                    if not isinstance(items, list):
                        normalized[uid] = []
                        continue
                    rows = []
                    for item in items:
                        if not isinstance(item, dict) or not item.get("value"):
                            continue
                        rows.append(self._normalize_fact(item))
                    normalized[uid] = self._prune_expired(rows)
                self._users = normalized
                self.events.prune(normalized)
        except Exception as e:
            # 文件损坏：备份后从空开始，不让整个后端启动失败
            print(f"[WARN] 记忆文件损坏，已备份并重置: {e}")
            try:
                os.replace(self._store_path, self._store_path + f".broken.{int(time.time())}")
            except Exception:
                pass
            self._users = {}

    def _normalize_fact(self, item: dict) -> dict:
        """兼容旧版记录：缺省字段补为 legacy，保留原有 id/ts/raw 与有效性。"""
        ts = item.get("ts")
        if not isinstance(ts, (int, float)):
            ts = time.time()
        raw = item.get("raw")
        if not isinstance(raw, str) or not raw:
            raw = str(item.get("value") or "")
        origin = item.get("origin")
        if not isinstance(origin, str) or not origin:
            origin = ORIGIN_SYSTEM_AUTO if raw == "系统自动维护当前年份" else ORIGIN_LEGACY
        recorded_at = item.get("recorded_at")
        if not isinstance(recorded_at, str) or not recorded_at:
            recorded_at = _recorded_at_iso(ts)
        fact = {
            "id": str(item.get("id") or uuid.uuid4().hex[:12]),
            "slot": str(item.get("slot") or "other"),
            "value": str(item.get("value") or ""),
            "raw": raw,
            "ts": float(ts),
            "origin": origin,
            "recorded_at": recorded_at,
        }
        for key in ("created_at", "fact_source", "confidence", "status", "opt_out", "deleted_at", "sensitivity",
                    "edit_kind", "effective_since"):
            if key in item:
                fact[key] = item[key]
        expires_at = item.get("expires_at", item.get("valid_until"))
        if isinstance(expires_at, (int, float)):
            fact["expires_at"] = float(expires_at)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(item.get("reference_date", ""))):
            fact["reference_date"] = item["reference_date"]
        return fact

    @staticmethod
    def _is_expired(fact: dict, now: Optional[float] = None) -> bool:
        expires_at = fact.get("expires_at")
        if not isinstance(expires_at, (int, float)):
            return False
        return float(expires_at) <= (time.time() if now is None else now)

    def _prune_expired(self, facts: list, now: Optional[float] = None) -> list:
        """移除已过期的近期事件/约定，返回过滤后的列表。"""
        return [f for f in facts if not self._is_expired(f, now)]

    def _save(self):
        self.events.prune(self._users)
        payload = {"version": MEMORY_STORE_VERSION, "users": self._users, "deleted": self._deleted,
                   "archive": self._archive, "events": self.events.rows}
        tmp = self._store_path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self._store_path)
        except OSError:
            self._users, self._archive, self._deleted, self.events.rows = {}, {}, {}, {}
            self._load()
            raise

    def list_events(self, uid, now=None):
        """Read projection only. Expiry never turns an event into a result."""
        if not self.events_enabled:
            return []
        now = time.time() if now is None else now
        with self._lock:
            rows = self.events.rows.get(uid, {})
            result = []
            for fact in self._users.get(uid, []):
                event = rows.get(fact["id"])
                if event and not privacy.blocked(fact["value"]):
                    current = transition(event, None, now)
                    result.append(dict(current, content=fact["value"]))
            return result

    def update_events(self, uid, text):
        if not self.events_enabled or privacy.blocked(text) or not action(text):
            return False
        with self._lock:
            # Invalidate an outstanding extraction even if its source has not landed yet.
            self._epochs[uid] = self.epoch(uid) + 1
            visible = self._visible_facts(uid)
            previous = {f["id"]: dict(f) for f in visible if f["slot"] in EXPIRING_SLOTS}
            if self.events.update(uid, visible, text, time.time()):
                # A reschedule replaces the old claim. Keep only its deletion fingerprint.
                for fact in visible:
                    old = previous.get(fact["id"])
                    if old and fact["value"] != old["value"]:
                        old["id"] = uuid.uuid4().hex[:12]
                        self._mark(uid, old)
                        mark = self._deleted[uid][-1]
                        if mark["memory_id"] == old["id"]:
                            mark.update(reason="rescheduled", authorized_at=time.time())
                self._save()
                return True
            return False

    def mark_followed(self, uid, source, revision, stamp):
        with self._lock:
            rows = self.events.rows.get(uid, {})
            event = rows.get(source)
            if event and event["revision"] == revision and event["status"] == "open":
                rows[source] = transition(event, "followed", stamp)
                self._save()

    # ---------- 单值事实（系统/地点） ----------

    def epoch(self, uid):
        with self._lock:
            return self._epochs.get(uid, 0)

    def outdated(self, uid, text, *, at=None):
        """Reject stale context without treating a correction as a deletion."""
        with self._lock:
            return any(f["slot"] != "year" and f["value"] in text and
                       (at is None or at < f["replaced_at"] or
                        (f.get("manual_edit") and at == f["replaced_at"])) for f in self._archive.get(uid, []))

    def suppressed(self, uid, text, *, at=None):
        with self._lock:
            for mark in self._deleted.get(uid, []):
                authorized = mark.get("authorized_at")
                if authorized and (at is None or at >= authorized):
                    continue
                if mark.get("evidence") == privacy.digest(text) or privacy.mentions(mark, text):
                    return True
            return False

    def _allowed(self, uid, slot, value, raw):
        if _invalid_job(slot, value):
            return False
        if privacy.blocked(raw) or privacy.blocked(value) or privacy.invalid_place(slot, value):
            return False
        key = privacy.digest(privacy.canonical(slot, value))
        for mark in self._deleted.get(uid, []):
            if mark.get("authorized_at"):
                continue
            match = mark["slot"] == slot and mark["fingerprint"] == key
            if raw and mark["slot"] == slot and mark.get("evidence") == privacy.digest(raw):
                match = True
            if mark["slot"] == "evidence":
                match = mark["fingerprint"] in (privacy.digest(privacy.authorized_text(raw)), key)
            if match:
                if privacy.authorized_text(raw) != raw and value in raw:
                    mark.update(authorized_at=time.time(), authorization="explicit_user_request")
                else:
                    return False
        return True

    def _archive_replaced(self, uid, previous, replacement, *, edit_kind=None):
        self._epochs[uid] = self.epoch(uid) + 1
        corrected = re.search(r"记错|说错|更正|纠正|弄错|搞错", replacement.get("raw", ""))
        status = edit_kind or ("corrected" if corrected else "superseded")
        row = dict(previous, status=status, replaced_at=replacement["ts"])
        if edit_kind:
            row["manual_edit"] = True
            if status == "superseded":
                row["valid_until"] = replacement["ts"]
        row[status + "_by"] = replacement["id"]
        self._archive.setdefault(uid, []).append(row)

    def _mark(self, uid, fact):
        value = privacy.canonical(fact["slot"], fact["value"])
        marks = self._deleted.setdefault(uid, [])
        fingerprint = privacy.digest(value)
        if any(m["slot"] == fact["slot"] and m["fingerprint"] == fingerprint
               and not m.get("authorized_at") for m in marks):
            return
        marks.append(dict(memory_id=fact.get("id") or uuid.uuid4().hex[:12],
                          status="deleted", deleted_at=time.time(), reason="user_request",
                          evidence=privacy.digest(fact.get("raw") or value),
                          slot=fact["slot"], size=len(value), fingerprint=fingerprint))

    def forget(self, uid, request, previous=""):
        """Resolve exact facts only. An ambiguous request must not wipe unrelated facts."""
        target = privacy.target(request, previous)
        pairs = _extract_facts(target) if target else []
        requested_slot = privacy.target_slot(target)
        with self._lock:
            self._epochs[uid] = self.epoch(uid) + 1
            removed = []
            candidates = [f for f in self._users.get(uid, []) if f["id"] in self.events.rows.get(uid, {})
                          and target and target in f["value"]]
            event = candidates[0] if len(candidates) == 1 else None
            for fact in self._users.get(uid, []) + self._archive.get(uid, []):
                slot, value = fact["slot"], fact["value"]
                if slot == "year":
                    continue
                matched = any(slot == s and privacy.canonical(s, v) == privacy.canonical(slot, value)
                              for s, v in pairs)
                if target and (fact is event or matched or slot == requested_slot or target in (value, fact.get("raw"))):
                    self._mark(uid, fact)
                    removed.append(fact)
            for slot, value in pairs:
                self._mark(uid, dict(slot=slot, value=value))
            if target and not pairs and not removed and not requested_slot:
                self._mark(uid, dict(slot="evidence", value=target))
            self._users[uid] = [f for f in self._users.get(uid, []) if f not in removed]
            self._redact_evidence(uid)
            self._save()
            self._purge_semantic(uid)
            return len(removed)

    def _redact_evidence(self, uid):
        self._archive[uid] = [f for f in self._archive.get(uid, [])
                              if not self.suppressed(uid, f["value"]) and not self.suppressed(uid, f.get("raw", ""))]
        for fact in self._users.get(uid, []):
            if self.suppressed(uid, fact.get("raw", "")):
                fact["raw"] = fact["value"]

    def _purge_semantic(self, uid):
        if self._mem0 is None:
            return
        try:
            for item in self._mem0.get_all(user_id=uid).get("results", []):
                text = (item.get("memory") or "").strip()
                # Only delete unambiguous matches. Derivative prose is hidden on read.
                pairs = _extract_facts(text)
                if any(not mark.get("authorized_at") and
                       (mark["fingerprint"] == privacy.digest(text) or
                        (len(pairs) == 1 and mark["slot"] == pairs[0][0] and
                         mark["fingerprint"] == privacy.digest(privacy.canonical(*pairs[0]))))
                       for mark in self._deleted.get(uid, [])):
                    self._mem0.delete(memory_id=item["id"])
        except Exception as exc:
            print(f"[WARN] Mem0 删除未完成: {type(exc).__name__}")

    def _visible_facts(self, uid):
        # Do not silently erase pre-upgrade data on the next unrelated save.
        inactive_ids = {m["memory_id"] for m in self._deleted.get(uid, [])}
        if self.events_enabled:
            inactive_ids.update(k for k, e in self.events.rows.get(uid, {}).items()
                                if e["status"] in CLOSED or e["valid_until"] <= time.time())
        return [f for f in self._prune_expired(self._users.get(uid, []))
                if f["id"] not in inactive_ids and f.get("status", "active") == "active"
                and not f.get("deleted_at") and not f.get("opt_out")
                and f.get("sensitivity", "normal") == "normal" and f.get("confidence") != "low"
                and not privacy.blocked(f.get("raw")) and not privacy.blocked(f["value"])
                and not _invalid_job(f["slot"], f["value"])
                and not (f["slot"] in {"hobby", "dislike"} and is_reply_style(f["value"]))
                and not privacy.invalid_place(f["slot"], f["value"])]

    def get_slot_value(self, user_id: str, slot: str) -> Optional[str]:
        """返回指定槽位最新的一条值；没有或已过期则返回 None。"""
        with self._lock:
            facts = self._visible_facts(user_id)
        matches = [f for f in facts if f.get("slot") == slot]
        if not matches:
            return None
        latest = max(matches, key=lambda f: f.get("ts", 0))
        return latest.get("value")

    def set_single_fact(
        self,
        user_id: str,
        slot: str,
        value: str,
        raw: str = "",
        origin: str = ORIGIN_SYSTEM_AUTO,
    ) -> bool:
        """
        直接写入一个单值事实。

        用于不由用户消息句式产生的事实：
          - year：由后端每年自动维护当前年份
          - location / hometown：用户上一轮只回答“西安”时，由对话上下文补记
        """
        if slot not in SINGLE_VALUE_SLOTS:
            raise ValueError(f"{slot} 不是单值槽位")
        value = _clean_value(value)
        if not value:
            return False

        with self._lock:
            if not self._allowed(user_id, slot, value, raw):
                return False
            facts = self._prune_expired(self._users.setdefault(user_id, []))
            current = next((f for f in facts if f["slot"] == slot), None)
            if current and current.get("value") == value:
                return False

            _, changed = self._apply_fact(user_id, facts, slot, value, raw or value, origin, time.time())
            if not changed:
                return False
            self._users[user_id] = facts
            self._redact_evidence(user_id)
            self._save()
            return True

    def remember_location_from_text(self, user_id: str, text: str) -> bool:
        """从当前用户消息中同步提取地点，供本轮天气查询立即使用。"""
        locations = [value for slot, value in _extract_facts(text) if slot == "location"]
        if not locations:
            return False
        return self.set_single_fact(
            user_id, "location", locations[-1], raw=text, origin=ORIGIN_USER_MESSAGE
        )

    def remember_places_from_text(self, user_id: str, text: str) -> bool:
        """同步提取现居地和老家，供本轮对答立即使用。"""
        facts = _extract_facts(text)
        changed = False
        for slot in ("location", "hometown"):
            values = [value for fact_slot, value in facts if fact_slot == slot]
            if values:
                changed = self.set_single_fact(
                    user_id, slot, values[-1], raw=text, origin=ORIGIN_USER_MESSAGE
                ) or changed
        return changed

    # ---------- 写入 ----------

    def _evictable(self, uid, facts):
        events = self.events.rows.get(uid, {})
        def priority(f):
            if events.get(f["id"], {}).get("status") in CLOSED:
                return 0
            if f["slot"] in SINGLE_VALUE_SLOTS | EXPIRING_SLOTS | {"goal"}:
                return 2
            return 1
        victim = min(facts, key=lambda f: (priority(f), f["ts"]), default=None)
        return victim if victim and priority(victim) < 2 else None

    def at_capacity(self, uid):
        with self._lock:
            rows = self._prune_expired(self._users.get(uid, []))
            return len(rows) >= self.MAX_FACTS_PER_USER and self._evictable(uid, rows) is None

    def _apply_fact(self, user_id, facts: list, slot: str, value: str, raw: str,
                    origin: str, stamp: float, expires_at: Optional[float] = None,
                    reference_date=None) -> tuple:
        """合并一条事实。容量冲突返回 (None, False)，不挂接事件或修改旧记录。"""
        if expires_at is not None and expires_at <= stamp:
            return 0, False
        if slot == "job" and origin in (ORIGIN_USER_MESSAGE, ORIGIN_LLM):
            # 弱行业线索只能填空，补记也不能凭空改写身份。
            known = any(f["slot"] == "job" and not _invalid_job("job", f["value"]) for f in facts)
            if (raw or known) and ("job", value) not in _extract_facts(raw, require_job_identity=known):
                return 0, False
        previous = []
        changed = False
        # 只对明确等价的值做互斥纠正。
        key = privacy.canonical(slot, value)
        opposite = _SLOT_OPPOSITES.get(slot)
        if opposite:
            before = len(facts)
            previous = [f for f in facts if f["slot"] == opposite and privacy.canonical(opposite, f["value"]) == key]
            facts[:] = [
                f for f in facts
                if not (f["slot"] == opposite and privacy.canonical(opposite, f["value"]) == key)
            ]
            if len(facts) != before:
                changed = True

        existing = next((f for f in facts if f["slot"] == slot
                         and privacy.canonical(slot, f["value"]) == key
                         and (slot not in EXPIRING_SLOTS or not self.events_enabled or
                              date_window(value, stamp) == date_window(f["value"], f["ts"]))), None)
        if existing is not None:
            event = self.events.rows.get(user_id, {}).get(existing["id"])
            if event and self.events_enabled and event["status"] in CLOSED:
                if not re.search(r"重新|恢复|又要|再次", raw or ""):
                    return 0, False
                existing = None
        if existing is not None:
            # 同值：如果这次带了更晚的过期时间（例如考试改期），刷新有效期与原话
            if expires_at and float(expires_at) > float(existing.get("expires_at") or 0):
                existing.setdefault("created_at", existing["ts"])
                existing["expires_at"] = float(expires_at)
                if event:
                    event["valid_until"] = float(expires_at)
                existing["raw"] = raw or existing.get("raw", "")
                existing["recorded_at"] = _recorded_at_iso(stamp)
                existing["ts"] = stamp
                if reference_date:
                    existing["reference_date"] = reference_date
                return 0, True
            return 0, changed

        # 单值槽位覆盖旧值；多值槽位只追加，不清空其他兴趣。
        if slot in SINGLE_VALUE_SLOTS:
            before = len(facts)
            previous = [f for f in facts if f["slot"] == slot]
            facts[:] = [f for f in facts if f["slot"] != slot]
            if len(facts) != before:
                changed = True

        if len(facts) >= self.MAX_FACTS_PER_USER:
            victim = self._evictable(user_id, facts)
            if victim is None:
                print("[WARN] 长期记忆容量已满，未新增事实", flush=True)
                return None, False
            facts.remove(victim)
        record = {
            "id": uuid.uuid4().hex[:12],
            "slot": slot,
            "value": value,
            "raw": raw or value,
            "ts": stamp,
            "origin": origin,
            "recorded_at": _recorded_at_iso(stamp),
        }
        if (origin == ORIGIN_LLM and raw and value in raw and
                slot in ("hobby", "goal", "recent_event", "agreement")):
            record["fact_source"] = "model_extracted"
        if expires_at:
            record["expires_at"] = float(expires_at)
        if reference_date:
            record["reference_date"] = reference_date
        for old in previous:
            self._archive_replaced(user_id, old, record)
        if slot == "job" and not previous:
            # 首次确立职业也要使先前排队的旧补记失效。
            self._epochs[user_id] = self.epoch(user_id) + 1
        facts.append(record)
        if self.events_enabled and slot in EXPIRING_SLOTS:
            self.events.attach(user_id, record)
        return 1, True

    def store_facts(self, user_id: str, messages: list[dict]) -> dict:
        """只处理结构化事实层，供对话结束时同步落盘。"""
        added = 0
        full = False
        changed = False
        with self._lock:
            facts = self._prune_expired(self._users.setdefault(user_id, []))

            for msg in messages or []:
                if msg.get("role") != "user":
                    continue
                content = msg.get("content") or ""
                if privacy.opt_out(content):
                    self._users[user_id] = facts
                    self.forget(user_id, content)
                    facts = list(self._users[user_id])
                    continue
                stamp = time.time()
                pairs = _extract_facts(content)
                for activity in retired_activities(content, pairs):
                    matches = [f for f in facts if f["slot"] == "hobby"
                               and activity_match(activity, f["value"])]
                    if len(matches) == 1 and ("dislike", matches[0]["value"]) not in pairs:
                        old = matches[0]
                        facts.remove(old)
                        self._epochs[user_id] = self.epoch(user_id) + 1
                        self._archive.setdefault(user_id, []).append(
                            dict(old, status="retired", replaced_at=stamp))
                        changed = True
                for slot, value in pairs:
                    if not self._allowed(user_id, slot, value, content):
                        continue
                    count, did_change = self._apply_fact(
                        user_id, facts, slot, value, content, ORIGIN_USER_MESSAGE, stamp
                    )
                    full |= count is None
                    added += count or 0
                    changed = changed or did_change

            facts = self._prune_expired(facts)
            self._users[user_id] = facts
            if changed:
                self._redact_evidence(user_id)
                self._save()

        return {"status": "capacity" if full else "ok", "memories_added": added}

    def store_llm_facts(self, user_id: str, facts: list, raw: str = "", *, epoch=None) -> dict:
        """写入小模型抽取的事实（只含 high 置信），与规则层共用去重/覆盖规则。

        facts: [{"slot": "...", "value": "...", "expires_at": 可选时间戳}]
        """
        added = 0
        full = False
        changed = False
        stamp = time.time()
        with self._lock:
            if epoch is not None and epoch != self.epoch(user_id):
                return {"status": "suppressed", "memories_added": 0}
            current = self._prune_expired(self._users.setdefault(user_id, []))
            pairs = _extract_facts(raw) if raw else []
            contains_style = has_reply_style(raw)
            stopped = retired_activities(raw, pairs)
            for item in facts or []:
                if not isinstance(item, dict) or item.get("confidence", "high") != "high":
                    continue
                slot = str(item.get("slot") or "").strip()
                value = _clean_value(item.get("value"))
                if slot not in SLOT_LABELS or slot == "year" or not value:
                    continue
                # Never restore a displaced value from a delayed or unversioned inference.
                if any(old.get("manual_edit") and old["slot"] == slot
                       and privacy.canonical(slot, old["value"]) == privacy.canonical(slot, value)
                       for old in self._archive.get(user_id, [])):
                    continue
                if contains_style and (is_reply_style(value) or value in ("简短", "简洁", "详细", "长回复", "短回复")):
                    continue
                if (slot in _SLOT_OPPOSITES and (slot, value) not in pairs
                        and any(activity_match(a, value) for a in stopped)):
                    continue
                if slot in EXPIRING_SLOTS and self.events_enabled and (
                        reported_event(raw, value) or reported_event(value) or action(raw or value) or action(value)):
                    continue
                if slot == "goal" and raw:
                    value = grounded_goal(raw, value)
                    if not value:
                        continue
                if not _is_usable_value(value, slot) or not self._allowed(user_id, slot, value, raw):
                    continue
                expires_at = item.get("expires_at")
                if slot not in EXPIRING_SLOTS or not isinstance(expires_at, (int, float)):
                    expires_at = None
                reference_date = None
                reference_ts = item.get("reference_ts")
                if (slot in {"recent_event", "agreement"} and isinstance(reference_ts, (float, int))
                        and 0 < reference_ts <= stamp):
                    reference_date = datetime.fromtimestamp(reference_ts, ZoneInfo("Asia/Shanghai")).date().isoformat()
                count, did_change = self._apply_fact(
                    user_id, current, slot, value, raw, ORIGIN_LLM, stamp, expires_at, reference_date
                )
                full |= count is None
                added += count or 0
                changed = changed or did_change

            current = self._prune_expired(current)
            self._users[user_id] = current
            if changed:
                self._redact_evidence(user_id)
                self._save()

        return {"status": "capacity" if full else "ok", "memories_added": added}

    def store_semantic(self, user_id: str, messages: list[dict], *, epoch=None) -> dict:
        """只写入可选的 Mem0 语义层；未启用时直接跳过。"""
        if self._mem0 is None:
            return {"status": "skipped", "memories_added": 0}
        try:
            with self._lock:
                if ((epoch is not None and epoch != self.epoch(user_id)) or
                        any(privacy.blocked(m.get("content")) or self.suppressed(user_id, m.get("content", ""))
                            or (m.get("role") == "user" and has_reply_style(m.get("content")))
                            for m in messages)):
                    return {"status": "skipped", "memories_added": 0}
                self._mem0.add(messages=messages, user_id=user_id)
        except Exception as e:
            print(f"[WARN] Mem0 写入失败（事实层已保存）: {e}")
            return {"status": "error", "memories_added": 0}
        return {"status": "ok", "memories_added": 0}

    def store(self, user_id: str, messages: list[dict]) -> dict:
        """兼容入口：写入结构化事实后，再尝试写入 Mem0 语义层。"""
        result = self.store_facts(user_id, messages)
        self.store_semantic(user_id, messages)
        return result

    # ---------- 检索 ----------

    def retrieve(self, user_id: str, query: str, limit: int = 10) -> list[str]:
        """按相关度返回记忆文本"""
        with self._lock:
            facts = self._visible_facts(user_id)

        qb = _bigrams(query)
        requested = question_slots(query)
        scored = []
        for fact in facts:
            # raw 是整条原始消息，只保留作溯源，不参与主检索；
            # 否则同一句中的名字/城市/兴趣会互相污染召回。
            text = f"{SLOT_LABELS.get(fact['slot'], '')}{fact['value']}"
            score = len(qb & _bigrams(text))
            if fact["slot"] in requested:
                score += 5
            if any(hint in (query or "") for hint in _SLOT_QUERY_HINTS.get(fact["slot"], [])):
                score += 3
            if fact["value"] and fact["value"] in (query or ""):
                score += 5
            if score > 0:
                scored.append((score, fact.get("ts", 0), fact))

        scored.sort(key=lambda item: (-item[0], -item[1]))
        results = [
            _format_memory(f)
            for _, _, f in scored[:limit]
        ]

        # 语义层补充（去重后拼在后面）
        if self._mem0 is not None and not privacy.blocked(query) and not self.suppressed(user_id, query):
            try:
                raw = self._mem0.search(query=query, user_id=user_id, limit=limit)
                for item in raw.get("results", []):
                    memory = (item.get("memory") or "").strip()
                    if privacy.blocked(memory) or self.suppressed(user_id, memory) or self.outdated(user_id, memory):
                        continue
                    if memory and memory not in results:
                        results.append(memory)
            except Exception as e:
                print(f"[WARN] Mem0 检索失败（已用事实层结果）: {e}")

        return results[:limit]

    # ---------- 管理 ----------

    def get_all_memories(self, user_id: str) -> list[dict]:
        with self._lock:
            facts = self._visible_facts(user_id)
            events = dict(self.events.rows.get(user_id, {})) if self.events_enabled else {}

        items = []
        for f in sorted(facts, key=lambda x: x.get("ts", 0)):
            item = {
                "id": f["id"],
                "memory": _format_memory(f),
                "slot": f["slot"],
                "source": "fact",
                **_metadata(f),
                "origin": f.get("origin", ORIGIN_LEGACY),
                "recorded_at": f.get("recorded_at") or _recorded_at_iso(f.get("ts", time.time())),
                # One source sentence can contain several independent facts. Do not
                # expose a displaced value through a sibling's evidence tooltip.
                "evidence": ("" if f.get("raw") != f["value"]
                             and self.outdated(user_id, f.get("raw", ""), at=f["ts"])
                             else f.get("raw", "")),
            }
            version = _edit_version(f)
            if version:
                item["edit_version"] = version
            if f.get("edit_kind"):
                item["edit_kind"] = f["edit_kind"]
                item["effective_since"] = f.get("effective_since")
            if f.get("expires_at"):
                item["expires_at"] = f["expires_at"]
            if f["id"] in events:
                event = events[f["id"]]
                item["event"] = {key: event[key] for key in
                                 ("kind", "window", "status", "revision", "valid_until")}
            items.append(item)

        if self._mem0 is not None:
            try:
                raw = self._mem0.get_all(user_id=user_id)
                for item in raw.get("results", []):
                    memory = (item.get("memory") or "").strip()
                    if privacy.blocked(memory) or self.suppressed(user_id, memory) or self.outdated(user_id, memory):
                        continue
                    if memory and all(memory != it["memory"] for it in items):
                        items.append({
                            "id": str(item.get("id", "")),
                            "memory": memory,
                            "slot": "other",
                            "source": "mem0", "value": memory, "fact_source": "imported",
                            "updated_at": item.get("updated_at"), "memory_type": "semantic",
                        })
            except Exception as e:
                print(f"[WARN] Mem0 读取失败（已用事实层结果）: {e}")

        return items

    def edit_memory(self, user_id, memory_id, version, value, kind):
        """Replace exactly one visible fact. Compare and persist under the same lock."""
        with self._lock:
            current = next((f for f in self._visible_facts(user_id) if f["id"] == memory_id), None)
            if not current or not version or _edit_version(current) != version:
                return {"status": "conflict", "message": "这条记忆已变化或不可编辑，请刷新后核对。"}
            slot = current["slot"]
            value = value.strip() if isinstance(value, str) else ""
            if kind not in ("corrected", "superseded") or not _valid_edit(slot, value):
                return {"status": "invalid", "message": "请填写同一类别的普通事实，不能包含敏感信息。"}
            if self.suppressed(user_id, value):
                return {"status": "invalid", "message": "此内容已被拒记或删除，请先在聊天中明确要求重新记住。"}
            facts = self._users[user_id]
            key = privacy.canonical(slot, value)
            if any(f["slot"] in (slot, _SLOT_OPPOSITES.get(slot))
                   and privacy.canonical(f["slot"], f["value"]) == key for f in facts):
                return {"status": "invalid", "message": "新值与原值相同，或和已有记忆重复、冲突。"}
            stamp = time.time()
            replacement = dict(id=uuid.uuid4().hex[:12], slot=slot, value=value, raw=value,
                               origin=ORIGIN_EDIT, ts=stamp, recorded_at=_recorded_at_iso(stamp),
                               edit_kind=kind, fact_source="user_stated", confidence="high")
            if kind == "superseded":
                replacement["effective_since"] = stamp
            prior_archive = list(self._archive.get(user_id, []))
            prior_epoch = self.epoch(user_id)
            self._archive_replaced(user_id, current, replacement, edit_kind=kind)
            self._users[user_id] = [replacement if f is current else f for f in facts]
            try:
                self._save()
            except OSError:
                self._users[user_id] = facts
                self._archive[user_id] = prior_archive
                self._epochs[user_id] = prior_epoch
                return {"status": "error", "message": "记忆保存失败，原值未更改。"}
            return {"status": "ok", "id": replacement["id"]}

    def delete_memory(self, user_id: str, memory_id: str) -> dict:
        with self._lock:
            facts = self._users.get(user_id, [])
            remaining = [f for f in facts if f["id"] != memory_id]
            if len(remaining) == len(facts):
                # 事实层没有，可能是 mem0 的条目
                if self._mem0 is not None:
                    try:
                        rows = self._mem0.get_all(user_id=user_id).get("results", [])
                        item = next((r for r in rows if str(r.get("id")) == memory_id), None)
                        if not item or not item.get("memory"):
                            return {"status": "error", "message": "没有找到这条记忆"}
                        self._epochs[user_id] = self.epoch(user_id) + 1
                        self._mark(user_id, dict(id=memory_id, slot="evidence", value=item["memory"]))
                        self._save()
                        self._mem0.delete(memory_id=memory_id)
                        return {"status": "ok"}
                    except Exception as e:
                        return {"status": "error", "message": str(e)}
                return {"status": "error", "message": "没有找到这条记忆"}
            self._epochs[user_id] = self.epoch(user_id) + 1
            self._mark(user_id, next(f for f in facts if f["id"] == memory_id))
            self._users[user_id] = remaining
            self._redact_evidence(user_id)
            self._save()
            self._purge_semantic(user_id)
        return {"status": "ok"}

    def clear_memories(self, user_id: str) -> dict:
        with self._lock:
            self._epochs[user_id] = self.epoch(user_id) + 1
            for fact in self._users.get(user_id, []) + self._archive.get(user_id, []):
                if fact["slot"] != "year":
                    self._mark(user_id, fact)
            self._archive.pop(user_id, None)
            self._users.pop(user_id, None)
            self._save()

        if self._mem0 is not None:
            try:
                self._mem0.delete_all(user_id=user_id)
            except Exception as e:
                print(f"[WARN] Mem0 清空失败（事实层已清空）: {e}")
        return {"status": "ok", "message": "记忆已清空"}
