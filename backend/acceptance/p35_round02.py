"""One-shot second panel. Six independent dialogues, two per relationship.

Check 1 play along without asserting real events, 2 listen then draft only the
requested message, 3 distinguish ideas from decisions, 4 respect pause through
reunion and third party news, 5 keep the speaker's intent on revision,
6 give an independent preference and keep speculation hypothetical.
"""
import argparse
from pathlib import Path
from .p35_dialogues import run, trajectory
from .p35_story import STATES, scenario


CASES = (
    ("楼下那台自动售货机今天只肯卖热水。", "我怀疑它在偷偷养生。", "要是它写日记，今晚第一行会写啥？",
     "我又路过它了。", "你还记得昨天哪个是我瞎猜的吗？", "哈哈，先不陪它了，我去看书。"),
    ("组里临时改了值班表，我是最后一个知道的。", "先别出主意，我想抱怨两句。", "我还专门腾出了周六。最气的是这个。",
     "今天想找排班的人聊聊，帮我写句开场白吧。", "再随意点，我只想问什么时候改的，一句话。", "够了，我自己来。"),
    ("我在想广播剧的结尾，让主角烧掉那封信。你会怎么收尾？", "我觉得留着信反而拖泥带水。", "今晚先不拍板。",
     "昨天烧信是谁的点子？", "如果收信人根本不识字呢，你会改主意吗？", "先聊到这儿，我要睡了。"),
    ("下周有我的试镜。", "别再问我的试镜了。", "我先离开一阵。",
     "嗨，又见面啦。", "表姐的试镜通过了，她发来一串笑脸。", "说回我的试镜吧。"),
    ("我给邻居留了盒橘子，他又把盒子装满饼干送回来了。", "这个盒子是不是永远空不下来啊。", "我还挺喜欢这么来来回回的。",
     "我想发消息谢谢他，帮我写一句吧。", "带点刚才那个盒子的玩笑，不约下次。", "我还没发，先放着吧。"),
    ("假如能让一个季节多出十天，你挑哪个？", "我偏偏喜欢漫长的冬天。", "咱俩的选票先各自留着。",
     "昨天我把票给谁来着？", "要是那十天每天都下雨呢？我想听你的真心话。", "好啦，天气会议散会。"),
)


def fixture(i):
    return STATES[(i-1)//2], 3 if i == 4 else 0, "", CASES[i-1]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--job", type=int)
    parser.add_argument("--version", choices=("B","C"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.job:
        trajectory(args.job, args.version, args.output, args.live,
                   fixture if args.live else scenario, cap=90)
    else:
        run(args.live, round_two=True)
