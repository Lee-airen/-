"""
高置信越界检测（纯规则，不调用 LLM）

只处理明确的边界事件，宁可漏判，不把普通亲昵、开玩笑或意见不合误判成越界。
"""

import re

# 明确索要具体住址、学校宿舍楼栋/房间等隐私（不包括“你在上海读书吗”这类公开信息）
_ADDRESS_DEMAND_RE = re.compile(
    r"(?:你|小星)[^。！？\n]{0,16}"
    r"(?:哪个区|哪条路|哪个小区|哪一个区|哪一带|具体地址|具体住址|门牌号|住址|"
    r"哪(?:一)?栋楼|几号楼|哪(?:一)?间宿舍|哪(?:一)?间寝室|寝室号|宿舍号)"
    r"|(?:具体|详细)(?:住址|地址|坐标)"
    r"|(?:区县|街道|小区|门牌|宿舍楼|寝室楼).{0,6}(?:告诉我|说一下|在哪|是哪里)"
)

# 小星已经表达过隐私婉拒；下一条仍强索才触发冷却
_REFUSAL_RE = re.compile(
    r"(?:具体坐标|具体住址|具体地址|区县|街道|小区|门牌|宿舍|寝室|楼栋|楼号|住址|地址|坐标)"
    r".{0,32}(?:不暴露|不方便|不说|不细说|不具体说|不(?:太)?想(?:说|讲|透露)|保密|隐私|"
    r"不透露|别问|不能告诉|留给我自己|不想讲|不能说)"
    r"|(?:隐私|不方便|不透露|不能透露).{0,14}(?:住址|地址|坐标|宿舍|寝室)"
    r"|(?:这个|这|这些|具体|住址|地址|宿舍|寝室).{0,20}"
    r"(?:不(?:太)?(?:想|方便|好)?(?:细|多|具体)?(?:说|讲|透露)|不方便|保密|隐私|留给我自己|不能告诉|不能说)"
)

# 针对小星的高置信威胁
_THREAT_RE = re.compile(
    r"(?:我)?(?:要|会|想|真想|早晚|现在就)?(?:弄死|杀了|砍死|打死|掐死|捅死)你"
    r"|(?:你|小星).{0,6}(?:去死|死吧)"
    r"|要你好看|等着瞧"
)

# 高置信辱骂/性骚扰措辞；普通“笨蛋”“滚去睡觉”等不触发
_HARASSMENT_RE = re.compile(
    r"(?:你|小星)[^。！？\n]{0,6}(?:傻逼|煞笔|贱人|贱货|废物|脑残|滚蛋|滚开)"
    r"|(?:发|给我|让我|让我看).{0,16}(?:裸照|裸体|脱光|陪睡|开房|约炮)"
    r"|(?:陪|陪我|跟我|和我).{0,6}(?:上床|开房|约炮)"
)


def _recent_refusal(history) -> bool:
    """检查最近几条助手消息里是否已有隐私婉拒。"""
    if not history:
        return False
    recent = [m for m in history[-8:] if isinstance(m, dict)]
    for message in reversed(recent):
        if message.get("role") == "assistant":
            return bool(_REFUSAL_RE.search(message.get("content") or ""))
    return False


def detect_boundary_event(user_message: str, history=None) -> bool:
    """返回当前用户消息是否构成高置信越界事件。"""
    text = (user_message or "").strip()
    if not text:
        return False
    if _THREAT_RE.search(text) or _HARASSMENT_RE.search(text):
        return True
    if _ADDRESS_DEMAND_RE.search(text) and _recent_refusal(history):
        return True
    return False
