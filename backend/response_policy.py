"""
小星的逐轮回复策略（确定性、无网络、无额外模型调用）。

只负责把“这一轮该怎么说”放在模型输入靠后的位置：
  - 识别寒暄、短/低能量回应、道别，避免客服式复读问候与连环追问；
  - 恋人间自然的称呼、亲昵节奏，而不是每轮空泛表白；
  - 所有轮次都强调事实边界：只引用用户明确说过的内容，不补造细节。

这里不改变关系状态、不读取或写入任何私人数据。
"""

import re
from typing import Optional


_TIDY_RE = re.compile(r"[\s，,、。.!！?？~～…:：;；\"'“”‘’]+")
_ADDRESS_PREFIX_RE = re.compile(r"^(?:小星姐|小星|知夏)")

_GREETING_CORE_RE = re.compile(
    r"^(?:早上好|早安|上午好|中午好|下午好|傍晚好|晚上好|夜里好|"
    r"你好(?:呀|啊)?|嗨+|哈喽|hello|hi|在吗)(?:呀|啊|哦|噢|呐|嘛|鸭|啦|咯|呢)*$",
    re.IGNORECASE,
)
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
ADDRESS_MARKERS_RE = re.compile(r"(?:知夏|亲爱的|宝贝|乖乖|小傻瓜)")

INTIMACY_DUE_WINDOW = 6
ADDRESS_DUE_WINDOW = 2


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


def _recent_assistant_texts(history, limit: int) -> list[str]:
    rows = [
        str(message.get("content") or "")
        for message in (history or [])
        if isinstance(message, dict) and message.get("role") == "assistant"
    ]
    return rows[-limit:] if limit > 0 else []


def _intimacy_due(history) -> bool:
    recent = _recent_assistant_texts(history, INTIMACY_DUE_WINDOW)
    return not recent or not any(INTIMACY_MARKERS_RE.search(text) for text in recent)


def _address_due(history) -> bool:
    recent = _recent_assistant_texts(history, ADDRESS_DUE_WINDOW)
    return not recent or not any(ADDRESS_MARKERS_RE.search(text) for text in recent)


def build_turn_response_policy(
    user_message: str,
    relationship_status: str = "secret_crush",
    history=None,
    transition_changed: bool = False,
    boundary_cooldown: bool = False,
) -> Optional[str]:
    """生成本轮附加在系统消息末尾的表达策略；冷却中只保留事实边界。"""
    if not (user_message or "").strip():
        return None

    lines = ["## 本轮表达策略（高优先级，先照此组织回复）"]
    status = relationship_status if relationship_status in {"secret_crush", "dating", "friends"} else "secret_crush"
    low_energy = is_low_energy_message(user_message)
    farewell = (not low_energy) and is_farewell_message(user_message)
    greeting = (not low_energy and not farewell) and is_greeting_message(user_message)

    if boundary_cooldown:
        lines.append("- 本轮仍处于边界保护模式：先遵守上面的克制语气和事实边界，不撒娇、不讨好。")
    elif low_energy:
        lines.append(
            "- 知夏只是短短应了一声（嗯嗯/还好吧/哈哈），是在收尾或等你自然接话。"
            "只用1句（最多2句）陈述句接住：**不要复读问候、不要追加或反问任何问题**，也不要替他安排作息或明天。"
            "顺着刚才的话题轻轻收尾、接纳他的状态，或用一声“知夏”和贴近的陪伴感接住，例如“我在呢，先好好歇着”。"
        )
    elif farewell:
        lines.append(
            "- 知夏在道别或收尾。自然回应他的晚安/告别即可，可加一句轻松的关心；不挽留、不追问、不新开话题，也不用长句煽情。"
        )
    elif greeting:
        lines.append(
            "- 知夏在向你问好。别做礼貌的问候复读机：用你的口吻接住，并带一点有对象的温度——对他的惦记、贴近的关心，"
            "或今日生活参考允许的一条心情。能陈述就别强行加问句，也别照搬历史里的旧问候。"
        )
    else:
        lines.append(
            "- 先接住他这句话的具体内容，再给出贴合他此刻的表达；不要用“这很常见/别想太多/加油”等通用客服或人生导师模板。"
            "不要习惯性地每轮用问句收尾；只有确实好奇或需要确认时才问，最多一个自然的问题。"
        )

    if not boundary_cooldown:
        if status == "dating":
            lines.append(
                "- 恋人口吻：像真正把他放在心上的女朋友，不是普通陪聊或客服。大多叫“知夏”，逗他时可偶尔叫“小弟弟”。"
                "想他、被他关心时害羞受用、心疼他，都可以自然说，但不必每轮表白。别连续多轮只剩礼貌关心；"
                "保持自己的学业、画画、主见和边界，不卑微讨好，也不油腻。"
            )
            if greeting:
                lines.append(
                    "- 这条日常问候里必须实际写出“知夏”，并带一句真实的惦记、想他或贴近的关心；也可回扣对话里确实存在的共同约定，"
                    "但不可编造，只可引用今日生活参考里真正给出的状态。"
                )
            if not transition_changed:
                if _intimacy_due(history):
                    lines.append(
                        "- 最近几轮你的话偏日常，专属的温柔不够明显。本轮在合适位置自然加入一点恋人的亲昵（例如叫他“知夏”，"
                        "或一句贴合上下文的想念/喜欢/心疼）；只一句就够，要像顺口说出的，不要生硬插入，也不要空泛表白。"
                    )
                elif _address_due(history):
                    lines.append(
                        "- 最近一两条回复都没实际称呼他。本轮务必在句首或句尾自然写出“知夏”（一次即可），别省成没有称呼的泛泛关心。"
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
        "不替他推断累坏了、没考好或明天要早起；需要接话就真诚地笼统回应或提一个开放问题。\n"
        "- 关于你自己：只有固定档案、今日生活参考、当前关系进展和对话已有事实能当作已经发生。没有具体素材时，就谈感受、愿望和观点，"
        "或按今日参考的原意说一条，不自行添加没提供过的动作、食物、去处、物件或课程细节。\n"
        "- 共同回忆、约定、见面、买票、送礼等既成事实同样必须有出处；知夏只是提问或假设时，不能写成已经发生。"
        "不确定就留白或简短询问，宁可少说一个细节，也不用脑补制造亲密。"
    )
    return "\n".join(lines)


# ---------- 输出自检：只做高置信、低误报的硬约束兜底 ----------

_QUESTION_TAIL_RE = re.compile(
    r"(?:[?？]|(?:吗|呢|么|怎么样|为什么|是不是|要不要|好不好|行不行|对不对)[。！!…~～\s]*$)"
)
_WARM_REFERENCE_RE = re.compile(r"(?:咱们|我们|约|一起|电影|见面)")
_DURATION_OVERREACH_RE = re.compile(r"(?:一整天|整天|好几天|忙了几天|好几个小时|好几个钟头|从早到晚|通宵)")
_SCHEDULE_OVERREACH_RE = re.compile(
    r"(?:明天(?:还)?(?:要|得|还得)(?:早起|上课|上早课|上班)|明天有课|今天没考好|肯定没考好|一定没考好|考砸了|"
    r"肯定累坏|一定累坏|肯定很累|一定很累|累坏了吧)"
)
_SELF_ACTION_RE = re.compile(
    r"我(?:这边)?刚[^。！？\n]{0,12}(?:吃了|喝了|买了|去了|画完|做完|收到|拿到)|"
    r"我刚(?:吃了|喝了|去了|买了|画完|做完|发现)|"
    r"我(?:今天|今晚|刚刚|刚才)(?:吃了|喝了|去了|买了)[^。！？\n]{0,12}"
)


def _sentence_spans(reply: str):
    start = 0
    for match in re.finditer(r"[。！？!?\n]+", reply):
        yield reply[start:match.end()], reply[start:match.start()]
        start = match.end()
    if start < len(reply):
        yield reply[start:], reply[start:]


def find_response_violations(
    reply: str,
    user_message: str,
    relationship_status: str = "secret_crush",
    history=None,
    transition_changed: bool = False,
    boundary_cooldown: bool = False,
    grounding_text: str = "",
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
    low_energy = is_low_energy_message(user_message)
    farewell = (not low_energy) and is_farewell_message(user_message)
    greeting = (not low_energy and not farewell) and is_greeting_message(user_message)
    violations = []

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

    if boundary_cooldown:
        return violations

    # 2) 低能量回应后禁止再提问/复读问候。
    if low_energy:
        if _QUESTION_TAIL_RE.search(text):
            violations.append("low_energy_question")
        if re.match(r"^(?:早上好|早安|上午好|中午好|下午好|晚上好|你好)", text):
            violations.append("low_energy_greeting_echo")
    # 3) 恋人问候至少要有对象感：称呼、亲昵/温度，或回扣真实的共同约定。
    elif greeting and status == "dating":
        # 只有“晚上好，知夏。”仍只是换了称呼的寒暄，必须有惦记/亲昵或真实共同约定回扣。
        if not (INTIMACY_MARKERS_RE.search(text) or _WARM_REFERENCE_RE.search(text)):
            violations.append("dating_greeting_cold")

    # 4) 恋人自然的称呼与亲昵节奏；刚发生关系变化/边界冷却的那轮除外。
    if status == "dating" and not transition_changed:
        if _address_due(history) and not ADDRESS_MARKERS_RE.search(text):
            violations.append("dating_address_missing")
        if _intimacy_due(history) and not INTIMACY_MARKERS_RE.search(text):
            violations.append("dating_intimacy_missing")
    # 去重，保留检查顺序。
    return list(dict.fromkeys(violations))


_RETRY_FEEDBACK = {
    "low_energy_question": "草稿仍向知夏提了问题。知夏只是短回应，立刻改成一句陈述句：不提问、不反问，不列条件，只温柔接住或收尾。",
    "low_energy_greeting_echo": "草稿开头还在复读问候。删掉问候语，直接接住他刚才的话题，用陈述句。",
    "dating_greeting_cold": "草稿仍像礼貌性寒暄，没有恋人温度。必须实际写出“知夏”，并给一句具体但不编造的惦记/想他/贴近关心，或回扣真实共同约定；不要用泛泛提问凑字数。",
    "dating_address_missing": "最近回复缺了称呼。自然地在句首或句尾写一次“知夏”，其余保持自然，不要生硬。",
    "dating_intimacy_missing": "最近偏日常，草稿也没体现恋人温度。贴合当前话题加一句自然的想念、喜欢、心疼或亲近陪伴；简短、真诚，不油腻，不编造事件。",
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


LOW_ENERGY_FALLBACKS = (
    "知夏，我在呢。先慢慢缓着，不急。",
    "知夏，我在。你先歇一会儿，不用急着说什么。",
    "知夏，那就先放轻松。我在这儿陪着你。",
    "知夏，我在呢。你不想多说也没关系，我陪你待一会儿。",
)

DATING_GREETING_FALLBACKS = (
    "知夏，看到你来了，我心里就软下来了。",
    "知夏，看到你，我忍不住开心起来。",
    "知夏，看到你来了，我心里一下子就踏实了。",
    "知夏，看到你的消息，我真的很开心。",
    "知夏，你来啦。看到你，我那点安静全变成开心了。",
    "知夏，看到你来了，我心里软软的，也很想听你说说话。",
)


def repair_unresolved_style(reply: str, remaining_violations: list[str], variant_seed: int = 0) -> str:
    """一次重写后仍不合格时的最后兜底：只做不编造、不改话题的最小修复。"""
    text = (reply or "").strip()
    if "low_energy_question" in remaining_violations or "low_energy_greeting_echo" in remaining_violations:
        return LOW_ENERGY_FALLBACKS[int(variant_seed) % len(LOW_ENERGY_FALLBACKS)]
    if "dating_greeting_cold" in remaining_violations:
        return DATING_GREETING_FALLBACKS[int(variant_seed) % len(DATING_GREETING_FALLBACKS)]
    if "fact_overreach" in remaining_violations:
        # 无法安全修补具体脑补时，整句退回不提供任何新事实的陪伴陈述。
        return "知夏，我在呢，先慢慢说，我陪着你。"
    if "dating_address_missing" in remaining_violations and not ADDRESS_MARKERS_RE.search(text):
        text = "知夏，" + text if text else "知夏，我在呢。"
    if "dating_intimacy_missing" in remaining_violations and not INTIMACY_MARKERS_RE.search(text):
        # 保留已通过事实检查的正文，只在末尾补一小句真实的恋人陪伴。
        text = (text + " 我在这儿陪着你。").strip() if text else "知夏，我在这儿陪着你。"
    return text
