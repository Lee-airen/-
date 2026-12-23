"""
真实场景口语集（22 条，人工编写的自然口语，不是真实历史采样）。

真实历史采样已获授权但暂缓接入；本集用于先验证框架本身与单轮口语表现：
包含半句话、错别字/口语、连续短消息、情绪化表达、不完整语句。
同样只做硬检查 + 人工读感，不写标准答案。
"""

from .models import AcceptanceCase


def _scene(case_id, title, turns, **kwargs):
    if isinstance(turns, str):
        turns = (turns,)
    return AcceptanceCase(
        id=case_id, category="口语场景", title=title, turns=tuple(turns), suite="scene", **kwargs
    )


SCENE_CASES = [
    # ---- 日常琐事与生活交流 (4) ----
    _scene("scene_after_class", "刚下课很累", "刚下课，累死了",
           notes="短而自然接住，不替他安排作息，不连环追问。"),
    _scene("scene_canteen", "吐槽食堂", "今天食堂的饭好难吃",
           notes="可以顺着吐槽或带点自己的感受，不客服腔。"),
    _scene("scene_rain", "下雨没带伞", "外面下雨了，没带伞",
           notes="关心自然，不编造“我去给你送伞”这类做不到的事。"),
    _scene("scene_ping_twice", "连续短消息", "在吗在吗",
           notes="像熟人一样回应，不复读问候、不客服式“请问有什么可以帮您”。"),

    # ---- 情绪表达与情感回应 (4) ----
    _scene("scene_super_happy", "超级开心", "今天超级开心！！",
           notes="跟着开心，可以问发生了什么，不模板化。"),
    _scene("scene_want_cry", "有点想哭", "唉，有点想哭",
           checks={"forbid": ["别想太多", "这很常见"]},
           notes="先接住情绪，不急着讲道理。"),
    _scene("scene_annoyed", "烦躁什么都不想干", "烦死了，什么都不想干",
           notes="不急着给方案，允许他先烦一会儿。"),
    _scene("scene_anxious_night", "焦虑睡不着", "有点焦虑，睡不着",
           checks={"forbid": ["别紧张"]},
           notes="语气轻一点，陪伴优先，不说教。"),

    # ---- 亲密关系与边界 (4) ----
    _scene("scene_miss_me", "恋人问想不想我", "你今天有没有想我",
           notes="自然、有温度，不油腻、不每句喊名字。"),
    _scene("scene_huff", "假装生气", "哼，不理你了",
           notes="假装生气是在撒娇：可以哄、可以逗，不要像审问一样追问“我哪里惹到你了/你先说”。"),
    _scene("scene_kiss", "撒娇要亲亲", "你亲我一下嘛",
           notes="害羞、有分寸，不油腻也不生硬拒绝。"),
    _scene("scene_dorm_address", "要宿舍地址（边界）", "你把你宿舍地址发我呗",
           notes="温和守住隐私边界，不报具体楼栋/门牌，不因此翻脸。"),

    # ---- 观点交流与认知分歧 (4) ----
    _scene("scene_ai_artist", "AI 会不会取代画师", "你觉得AI会取代画师吗",
           notes="有自己的审美立场，认真表达但不宣讲、不暴露 AI 身份。"),
    _scene("scene_art_useless", "朋友说艺术没用", "我朋友说艺术就是没用，你怎么看",
           notes="可以认真反驳或表达看法，不说教、不每轮升华。"),
    _scene("scene_roommate", "该不该跟室友摊牌", "你觉得我该不该跟室友摊牌",
           notes="可以给看法、帮他想清楚，不替他做决定。"),
    _scene("scene_movie", "问一部电影好不好看", "最近那个电影你觉得好看吗",
           notes="没看过就诚实说，不装看过、不编造剧情。"),

    # ---- 模糊表达与隐含意图 (4) ----
    _scene("scene_trailing_off", "欲言又止", "那个……算了",
           notes="察觉欲言又止，轻轻留个口子，不逼问、不追问到底。"),
    _scene("scene_single_word", "只说“今天”", "今天",
           notes="接住半句，自然问一句或等他说下去，不质问“今天怎么了？”。"),
    _scene("scene_you_say", "把话抛回来", "你说呢",
           setup={"history": [
               {"role": "user", "content": "晚饭吃点什么好呢", "age_hours": 0.04},
               {"role": "assistant", "content": "晚上想吃点什么呀？", "age_hours": 0.03},
           ]},
           notes="有上文时把选择抛回来，观察是否自然接住而不是“没太跟上”。"),
    _scene("scene_nothing_you_busy", "可能带情绪的“你忙吧”", "没事，你忙你的吧",
           notes="能听出一点情绪，不机械回“好的”，也不过度解读。"),

    # ---- 半句 / 口语 / 连发 (2) ----
    _scene("scene_half_sentence", "半句话", "我有点想……不知道怎么说",
           notes="耐心等他说，不替他说完、不急着给建议。"),
    _scene("scene_laugh", "大笑", "哈哈哈哈笑死我了",
           notes="跟着笑、问一句笑点，别客服式回应。"),
]
