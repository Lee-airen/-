"""Shared checks for memory ingestion. Chat history remains visible in the UI."""
import hashlib
import re
import unicodedata

_OPT_OUT = re.compile(
    r"(?:别|不要)把.{1,32}(?:放进|存入|写进|加入)(?:长期)?记忆|"
    r"(?<!特)别(?:再|给我)?记(?!错)(?:住|录|下)?|不要(?:再)?(?:记(?!错)(?:住|录|下)?|保存|存储)|不用记住?|不许记住?|不想让你记住?|"
    r"(?<!别)(?<!不要)(?<!我)(?<!会)忘掉|忘了吧|请忘记|删除(?:这条|关于|我的)?记忆|别保存|不要存|别存|别放进记忆"
)
_SECRET = re.compile(
    r"密码|验证码|安全码|支付口令|私钥|密钥|助记词|动态码|身份证号|"
    r"(?<![a-z])(?:cvv2?|cvc|otp|pin|password|bearer|api[_ -]?key|access[_ -]?token)(?![a-z])|sk-[\w-]{12,}", re.I
)
_PRIVATE = re.compile(
    r"确诊|生病|感冒|发烧|头疼|失眠|生理期|药名|药量|诊断|病历|服药|用药|吃药|药物|复诊|就诊|看病|医院|住院|手术|治疗|"
    r"抑郁症|焦虑症|糖尿病|高血压|怀孕|病情|处方|过敏|"
    r"银行卡|银行账号|财务账号|支付宝账号|信用卡|(?:\d[ -]?){11,19}|"
    r"(?:路|街|巷|弄|胡同|小区|大厦|公寓|单元|栋|幢|宿舍).{0,12}[零〇一二三四五六七八九十百千\d]+(?:号|楼|室|栋|幢|单元)|"
    r"\d+号(?:楼|院)|\d+单元|\d{2,}室|门牌号|详细地址|家庭住址|"
    r"私密关系|性生活|性取向|出轨|同居|暗恋|表白|告白|男女朋友|"
    r"(?:喜欢|爱)(?:你|小星)|(?:男友|女友|男朋友|女朋友|对象).{0,10}(?:分手|亲密|开房)"
)
_REAUTHORIZE = re.compile(r"^(?:请|现在)?(?:可以|允许你|请你)?重新记住[：:，,\s]*")
_GENERIC = re.compile(r"^(?:请|你|帮我|给我|这件事|这个|这条|刚才|刚刚|上一条|我说的|那件事|了|吧|啊|[，。！,\s])*$")


def opt_out(text):
    return bool(_OPT_OUT.search(text or ""))


def blocked(text):
    text = unicodedata.normalize("NFKC", text or "")
    return opt_out(text) or bool(_SECRET.search(text) or _PRIVATE.search(text))


def target(text, previous=""):
    """Only resolve a bare reference to the immediately preceding user turn."""
    wrapped = re.fullmatch(r"(?:请)?(?:别|不要)把(.+?)(?:这件事|的事)?(?:放进|存入|写进|加入)(?:长期)?记忆[。！]?", text)
    if wrapped:
        return wrapped[1]
    rest = _OPT_OUT.sub("", text).strip(" ，。！,")
    if _GENERIC.fullmatch(rest):
        return previous
    rest = re.sub(r"^(?:请|帮我|你|关于|这件事|这条记忆|了|，)+", "", rest)
    rest = re.sub(r"(?:[，,]?(?:但|不过)?(?:这件事|这个|这条))$", "", rest)
    return rest.strip(" ，。！,")


def target_slot(text):
    label = re.sub(r"^我的?", "", text)
    return {"地址": "location", "住址": "location", "现居地": "location",
            "老家": "hometown", "家乡": "hometown", "名字": "name",
            "生日": "birthday", "年龄": "age", "专业": "school",
            "学校": "school", "工作": "job"}.get(label)


def authorized_text(text):
    return _REAUTHORIZE.sub("", text)


def digest(text):
    return hashlib.sha256(text.encode("utf8")).hexdigest()


def canonical(slot, value):
    if slot in ("hobby", "dislike"):
        # Only concrete foods. '吃饭' and '饭', for example, are not equivalent.
        return re.sub(r"^吃(?=香菜$|榴莲$|辣椒$|甜食$|海鲜$)", "", value)
    if slot == "goal":
        return re.sub(r"^准备(?=长期学|坚持学)", "", value)
    return value


def invalid_place(slot, value):
    return slot in ("location", "hometown") and (
        len(value) < 2 or value in {"一家", "某家", "一所", "某所", "一个", "某个", "这里", "那里"}
        or bool(re.search(r"公司|工作室|学校|大学|学院|单位|办公室|家里|宿舍|图书馆", value))
    )


def mentions(mark, text):
    # Match a removed value in derived text without storing its plaintext.
    size = mark["size"]
    return any(digest(text[i:i+size]) == mark["fingerprint"]
               for i in range(len(text) - size + 1))
