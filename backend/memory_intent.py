"""Small shared vocabulary for questions about the user's own memories."""
import re

_QUESTION = re.compile(r"什么|谁|哪|啥|怎么|如何|干[嘛吗]|记得|记不记得|还记|来着|[?？]")
_OTHER = re.compile(r"^(?:你|他|她|小星|我(?:的)?(?:朋友|室友|同事|同学|爸|妈))(?!还?记|知道)")
_NAMES = {
    "hobby": (r"爱好|嗜好|兴趣|消遣|乐趣|热衷|爱玩|(?<!不)喜欢(?:做|玩|什么活动)|"
              r"(?<!不)(?:喜欢|爱)(?:什么|啥|哪[种项类个]?)(?:体育)?(?:运动|活动|项目)"),
    "dislike": r"不喜欢|讨厌|受不了|忌口|吃不惯|反感|嫌弃|排斥|不爱吃",
    "pet": r"宠物|小动物|萌宠|毛孩|小家伙|我家?养(?!成|活|生)|铲屎官|动物伙伴|那只.{0,8}(?:动物|品种)",
    "job": r"工作|职业|本职|从事|行业|岗位|行当|(?:做|干|靠)哪一?行",
    "school": r"专业|主修|学科|念.{0,5}系|大学.{0,4}学的|读什么",
    "goal": r"目标|理想|志向|梦想|长(?:远|期)(?:计划|追求|打算|心愿)|想达成|未来.{0,4}打算",
}
_SITUATIONS = {
    "hobby": r"解压|放松|打发.{0,3}时间|(?:业余|空闲|有空|闲下|闲暇|没安排|休息日).{0,12}(?:打发|做|干|玩|过)",
    "dislike": (r"(?:菜|饭|餐|便当|食材|吃的|点单).{0,14}(?:避|别|不碰|绕开|去掉|挑出|不要|不放)"
                r"|(?:避开|绕开|去掉|挑出|不放|不碰)(?:哪|什么|啥).{0,5}(?:食材|配料|菜|调料)"),
    "pet": r"喂食|投喂|喂粮|买粮|笼子|遛弯|猫粮|狗粮",
    "job": r"谋生|靠.{0,10}(?:吃饭|养活)|上班.{0,6}(?:干|做)|挣钱|赚钱|名片.{0,8}头衔",
    "school": r"(?:大学|念书|读书|上学).{0,8}(?:学的|研究|钻研)|报考.{0,6}方向|毕业证",
    "goal": r"朝.{1,8}努力|一直想.{0,5}(?:办成|做成|完成|实现|圆)|(?:以后|将来|未来).{0,8}(?:成为|实现)|立的?志|圆的?梦",
}
_PATTERNS = tuple({slot: re.compile(pattern) for slot, pattern in group.items()}
                  for group in (_NAMES, _SITUATIONS))


def question_slots(query, *, indirect=True):
    text = (query or "").strip()
    # Separate a vocative from the subject. Keep 小星的… and third-party subjects intact.
    text = re.sub(r"^(?:小星姐|小星)[，,、：:\s]+", "", text)
    if not _QUESTION.search(text) or _OTHER.search(text) or re.search(
        r"我该|我应不应该|我应该|怎么才能|给我推荐|帮我选|能不能|适合我|怎么学|如何放松", text
    ):
        return set()
    if "我" not in text and not re.search(r"家里|家中|咱家", text):
        return set()
    for group in _PATTERNS[:2 if indirect else 1]:
        slots = {slot for slot, pattern in group.items() if pattern.search(text)}
        if slots:
            return slots
    return set()
