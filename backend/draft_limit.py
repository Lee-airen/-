"""Read explicit maximum lengths for short writing tasks, and validate the delivered body."""
from dataclasses import dataclass
from typing import Optional
import re


_DIGITS = "零一二三四五六七八九"
_SMALL = r"[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九]"
_NUM = rf"[0-9]{{1,4}}|[一二两三四五]百(?:零?[一二三四五六七八九]|[一二三四五六七八九]十[一二三四五六七八九]?)?|{_SMALL}"
_LIMIT = re.compile(
    rf"(?:(?:不超过|最多|至多|限于|限|控制在|别超过)\s*({_NUM})\s*个?(?:汉字|中文字|字)"
    rf"|(?<![0-9零一二两三四五六七八九十百千万])({_NUM})\s*个?(?:汉字|字)(?:以内|之内|以下))"
)
_REQUEST = re.compile(r"写|拟|改成|改为|缩成|缩到|压缩|概括|总结|起名|取名|文案|标语|题词|标题|提示语|广告语")
_MULTIPLE = re.compile(r"(?:[两二三四五六七八九几2-9]|多)(?:句|条|个版本|版|份)|每(?:句|条|个)|再(?:给|加|解释)|并(?:解释|说明|注明|标注)|分别|附上|统计字数|告诉我.{0,5}字数")
_EXTRA = re.compile(rf"[（(，,。！!\s]*(?:(?:共计|一共|共|计|总共)?\s*(?:{_NUM})\s*个?(?:汉字|字)|字数[：:])")
_WRAPPED = re.compile(r'^(?:[^\n“「"]{0,18}[：:]\s*)?(?:“([^”]+)”|「([^」]+)」|"([^"]+)")(.*)$', re.S)


def _number(token):
    if token.isdecimal():
        return int(token)
    token = token.replace("两", "二")
    if "百" in token:
        hundreds, rest = token.split("百")
        return _DIGITS.index(hundreds) * 100 + (_number(rest.lstrip("零")) if rest else 0)
    tens, unit, ones = token.partition("十")
    if unit:
        return _DIGITS.index(tens or "一") * 10 + _DIGITS.index(ones or "零")
    return _DIGITS.index(token)


@dataclass(frozen=True)
class DraftLimit:
    maximum: Optional[int]
    single: bool
    count_punctuation: bool
    thanks_only: bool = False

    def instruction(self):
        scope = "一句" if self.single else "一份"
        counting = "标点计入" if self.count_punctuation else "标点不计入"
        size = f"最多{self.maximum}字，{counting}字数。" if self.maximum else ""
        purpose = "对方已帮过忙，只向对方道谢，别再请求帮忙、许诺回报或评价没试过的东西。" if self.thanks_only else ""
        return f"只输出{scope}可直接使用的正文。{size}{purpose}省去引言、字数统计和解释。"

    def body(self, draft):
        text = draft.strip()
        if self.thanks_only:
            text = re.sub(r"^(?:那就|可以|你可以|你就)?(?:简单|直接)?(?:说一句|写一句|这样写|这么说)[：:]\s*(?=谢谢|感谢|多谢)", "", text)
            if text.startswith("“") and "”" not in text:
                text = text[1:].strip()
        wrapped = _WRAPPED.fullmatch(text)
        if wrapped:
            tail = wrapped[4].strip()
            if not tail or _EXTRA.match(tail):
                text = next(part for part in wrapped.groups()[:3] if part).strip()
        if not text or re.search(rf"字数[：:]|(?:共计|一共|共)\s*(?:{_NUM})\s*个?字", text):
            return None
        if re.search(rf"(?:[（(]|\n)\s*(?:{_NUM})\s*个?(?:汉字|字)[）)]?[。！]?$", text):
            return None
        if self.single and re.search(r"[。！？!?…\n]+\s*[^。！？!?…\s]", text):
            return None
        count = len(text) if self.count_punctuation else len(re.findall(r"\w", text))
        return text if count and (self.maximum is None or count <= self.maximum) else None


def thank_you_limit(request, limit=None):
    if (not re.search(r"谢谢[他她您]|(?:想|要|表示|说声|说句|表达|帮我|向|写句|写一句).{0,8}(?:谢谢|致谢|道谢|感谢)|只谢|感谢信|感谢语", request) or _MULTIPLE.search(request)
            or re.search(r"请.{0,6}(?:吃|喝)|回礼|答谢|回报|下次我|回头我|好吃|好喝|尝过|尝了|吃过|喝过|顺便|再请|邀请", request)):
        return limit
    if limit:
        return DraftLimit(limit.maximum, limit.single, limit.count_punctuation, True)
    return DraftLimit(None, bool(re.search(r"一句|[写拟]句", request)), True, True)


def wrong_thanks(body):
    return bool(re.search(r"(?:下回|下次|回头|改天|明天|到时候).{0,8}(?:请|给|带|送|还|补|换我)|"
                          r"(?:我请|请你|请您).{0,4}(?:吃|喝)|麻烦你帮我.{0,6}一下|"
                          r"很好吃|很好喝|真好吃|真好喝", body))


def parse_limit(text):
    if (not _REQUEST.search(text) or _MULTIPLE.search(text)
            or re.search(r"先别写|不用写|不要写|我(?:刚|昨天|已经)?写了|检查.{0,10}字数", text)):
        return None
    limits = list(_LIMIT.finditer(text))
    if len(limits) != 1:
        return None
    maximum = _number(limits[0][1] or limits[0][2])
    if not 1 <= maximum <= 500:
        return None
    return DraftLimit(maximum, bool(re.search(r"一句|一行|单句", text)),
                      not bool(re.search(r"标点(?:符号)?不(?:算|计)|不(?:含|计|算|计入)标点", text)))
