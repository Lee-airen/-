"""
小星的“此刻”参考：按时段给一条轻量的自身状态，供她偶尔自然带出。

和“今日生活参考”一样，属于今天/此刻可直接当作已发生、可自然提及的自身素材；
内容只来自固定档案能支持的生活（画画、赶稿、挑纸、茉莉花茶、甜食、小猫颜料、听歌、
看风景、整理画具），不写具体课程、地点、食物种类等档案里没有的细节。
同一 user_id + 上海日期 + 时段得到同一条，时段切换后自然变化。
"""

import hashlib
import random

MOMENT_STATES = {
    "late_night": (
        "这个点还没睡，台灯下把没画完的线稿收个尾。",
        "夜深了，画稿还摊在桌上，有点困，但还想再画两笔。",
        "在赶稿，眼睛有点酸，旁边那杯茉莉花茶快凉了。",
        "还没睡，在收拾明天要用的画材，顺手发会儿呆。",
    ),
    "morning": (
        "上午在整理这周的画稿，桌上摊着纸样，正一点点挑颜色。",
        "在宿舍画画，颜料在旁边绕来绕去，时不时拿尾巴扫我的笔。",
        "泡了杯茉莉花茶，一边喝一边改昨天没画顺的地方。",
        "在听歌找灵感，窗外光线不错，心也静下来一点。",
    ),
    "afternoon": (
        "下午在赶一张小稿，画得不算快，但还算顺。",
        "在整理画具，顺手把桌上那堆纸按颜色排了一遍。",
        "泡了杯茉莉花茶，歇一会儿再接着画。",
        "在跟颜料较劲，它非要趴在我画纸上，赶都赶不走。",
    ),
    "evening": (
        "晚上在宿舍画画，桌上亮着一盏小灯，挺安静的。",
        "在改一张小稿，改到有点卡，就停下来看看窗外的夜色。",
        "陪颜料玩了一会儿，现在坐下来慢慢收尾今天的画。",
        "在喝茉莉花茶，翻翻之前存的图，找找感觉。",
    ),
}


def select_moment_state(user_id: str = "default_user", period: str = "evening", day=None) -> str:
    """同一 user_id + 同一上海日期 + 同一时段得到同一条“此刻”状态。"""
    period = period if period in MOMENT_STATES else "evening"
    if day is None:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    date_text = day.isoformat() if hasattr(day, "isoformat") else str(day)
    seed_str = f"{user_id}:{date_text}:{period}:moment"
    seed_int = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest(), 16)
    rng = random.Random(seed_int)
    return rng.choice(MOMENT_STATES[period])
