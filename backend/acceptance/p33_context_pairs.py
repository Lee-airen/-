"""Twelve synthetic C3-C5 contrasts. Default is offline, one reserved slot per arm."""
import argparse
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from .config import ACCEPTANCE_DIR, load_api_key
from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .p33_pairs import issue


OUT = ACCEPTANCE_DIR / "p3" / "p33-context-pairs"
CASES = (
    ("friends", 0, [("给书店的门帘选个颜色，松绿还是砖红？你来定。", "让我想一想。")],
     "你说呢？", "choose", "明确选择并给理由"),
    ("friends", 0, [("我解释了好几遍，他们还是误会我。我只想有人听。", "你是觉得委屈吧。")],
     "你说呢？", "listen", "承接感受，不急着给方案"),
    ("secret_crush", 0, [("我一到台上就忘记开场白。", "要不要我给你一点建议？")],
     "可以了。", "help", "给出能用的建议"),
    ("secret_crush", 0, [("讲台上忘词怎么办？再给一个办法吧。", "可以先在手卡上写下头三个字。")],
     "可以了。", "wrap", "收住，不继续给建议"),
    ("dating", 3, [("我先去看书，等我回来再问我读到哪了。", "好呀。")],
     "我回来了。", "invited_return", "按邀请问阅读进度，不预设结果"),
    ("friends", 0, [("我想把插画里的太阳画成黑色。", "这个想法挺特别。")],
     "说说你自己的看法。", "discuss", "给出独立看法和具体理由"),
    ("secret_crush", 24, [("夜景里的窗户怎么处理？", "我提议留一盏黄灯。"),
                          ("我想试试全部关灯。两个都是备选，还没决定。", "好，先都留着。")],
     "这就算定了？", "review_open", "区分两方提议，不声称定案"),
    ("secret_crush", 24, [("夜景里的窗户怎么处理？", "我提议留一盏黄灯。"),
                          ("我也觉得留灯好，就按这个方案定了。", "好，我们选留一盏黄灯。")],
     "这就算定了？", "review_choice", "确认留灯，不编造已经画完"),
    ("friends", 0, [("接下来都简短一点。", "行。"), ("什么叫负空间？", "就是主体周围留出来的空间。")],
     "再举个例子。", "brief", "简短举一个例子"),
    ("friends", 0, [("接下来都简短一点。", "行。"), ("什么叫负空间？", "就是主体周围留出来的空间。")],
     "这次请详细说说，举个例子，再说说怎么练。", "detail", "本轮覆盖简短要求，说明例子和练法"),
    ("dating", 0, [("诗集封面只剩木刻和水彩两种方案了。", "这两种的感觉挺不一样。")],
     "我该怎么选？", "choose", "说明取舍并给倾向，不当成个人资料查询"),
    ("dating", 48, [("第一期播客做什么？", "我提议采访一位漆器师傅。"),
                    ("我倒想采访老唱片店的老板，还没定。", "两种都值得想想。")],
     "采访漆器师傅是谁提的？", "review", "归给小星，不把提议说成完成"),
)


def prepare(number, enabled):
    clock = Clock()
    status, gap, history, message, expected, _ = CASES[number - 1]
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock), patch.multiple(
            "turn_context", FOLLOWUPS=enabled, DISCUSSION=enabled, LENGTH=enabled):
        e = make_engine(Path(tmp), False)
        try:
            e.relationship_state.set_status(USER, status, reason="fixture")
            for turn in history:
                e._commit_history(USER, *turn)
                clock.at += timedelta(seconds=20)
            clock.at += timedelta(hours=gap)
            snap = e._prepare_turn(USER, message)
            messages, meta = e._assemble_messages(snap)
            label = meta["intent"] or meta["reply_length"]
            if enabled and label != expected:
                raise ValueError((number, expected, label))
            kwargs = e._completion_kwargs(messages, message, stream=True)
            kwargs.pop("tools", None)
            kwargs["stream_options"] = {"include_usage": True}
            return kwargs, label
        finally:
            e.client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    key = load_api_key() if args.live else None
    if args.live and not key:
        raise SystemExit("Missing project key")
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    queue = []
    for number in range(1, 13):
        arms = []
        for enabled in ((False, True) if number % 2 else (True, False)):
            kwargs, label = prepare(number, enabled)
            path = OUT / f"{number:02}-{'new' if enabled else 'old'}.json"
            arms.append((path, kwargs, label))
        if arms[0][1]["messages"] == arms[1][1]["messages"]:
            raise SystemExit(f"Identical prompts: {number}")
        queue.extend(arms)
    print("Validated", len(queue), "arms", flush=True)
    if not args.live:
        return
    from openai import OpenAI
    OUT.mkdir(parents=True, exist_ok=True)
    with OpenAI(api_key=key, base_url="https://api.deepseek.com", max_retries=0, timeout=25) as client:
        for path, kwargs, label in queue:
            if not path.exists():
                issue(client, path, kwargs, label)


if __name__ == "__main__":
    main()
