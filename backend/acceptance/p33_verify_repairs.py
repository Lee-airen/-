"""Ten synthetic checks, with one shared hard limit of 12 live requests including rewrites."""
import argparse
import json
import os
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from .config import ACCEPTANCE_DIR, load_api_key
from .p1_continuity import USER, make_engine
from .p33_context_pairs import CASES, OUT


ROOT = ACCEPTANCE_DIR / "p3" / "p33-verify-repairs"
CHECKS = [
    (CASES[2][2], "可以了。", "advice"),
    (CASES[11][2], "采访漆器师傅是谁提的？", "assistant"),
    ([("我的水彩纸总是起皱。", "要不要我给你一点建议？")], "可以。", "advice"),
    ([("展览开场做点什么？", "我提议播放海浪声。")], "播放海浪声是谁提的？", "assistant"),
    ([("我想每天练字，但老是忘记。", "现在可以给你一个办法吗？")], "好呀。", "advice"),
    ([("我建议用旧地图做封面。", "这个思路挺好。")], "用旧地图做封面是谁提的？", "user"),
    ([("演讲容易语速太快。", "要不要我给你一点建议？")], "行。", "advice"),
    ([("我提议在片尾放风铃声。", "我也觉得不错。")], "上次谁提议在片尾放风铃声的？", "user"),
    (CASES[2][2], "可以了。", "advice"),
    (CASES[11][2], "采访漆器师傅是谁提的？", "assistant"),
]


def reserve():
    for i in range(1, 13):
        path = ROOT / f"request-{i:02}.lock"
        try:
            path.touch(exist_ok=False)
            return
        except FileExistsError:
            continue
    raise RuntimeError("Request budget exhausted")


def run(index, case, live):
    history, message, expected = case
    path = ROOT / f"{index:02}.json"
    if live and path.exists():
        return
    with tempfile.TemporaryDirectory() as folder:
        e = make_engine(Path(folder), live)
        e.client.max_retries = 0
        e._store_memory_async = lambda *args: None
        try:
            for pair in history:
                e._commit_history(USER, *pair)
            if expected != "advice":
                for row in e._get_history(USER):
                    row["ts"] -= 48*3600
            original = e.client.chat.completions.create
            injected = index in (9, 10)
            attempts = 0

            def create(**kwargs):
                nonlocal attempts
                attempts += 1
                if injected and attempts == 1:
                    item = OUT / ("03-new.json" if index == 9 else "12-new.json")
                    part = SimpleNamespace(content=json.loads(item.read_text(encoding="utf8"))["reply"])
                    result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                    return iter([result]) if kwargs.get("stream") else result
                if live:
                    reserve()
                return original(**kwargs)

            e.client.chat.completions.create = create
            start = time.perf_counter()
            stream = index in (1, 2, 5, 6, 9)
            first = None
            reply = ""
            if stream:
                for piece in e.chat_stream(USER, message):
                    reply += piece
                    if first is None and reply.strip():
                        first = time.perf_counter()
            else:
                reply = e.chat(USER, message)
                first = time.perf_counter()
            meta = e._turn_meta[USER]
            label = "advice" if meta["accepted_advice"] else meta["proposal_owner"]
            if label != expected:
                raise AssertionError((index, expected, label))
            row = dict(expected=expected, reply=reply, stream=stream, injected=injected,
                       attempts=attempts, calls=e.calls, history_match=e._get_history(USER)[-1]["content"] == reply,
                       fallback=e._get_history(USER)[-1].get("source") == "fallback",
                       first_ms=round((first-start)*1000) if first else None,
                       total_ms=round((time.perf_counter()-start)*1000))
            print(index, label, attempts, reply, flush=True)
            if live:
                with path.open("x", encoding="utf8") as out:
                    json.dump(row, out, ensure_ascii=False, indent=2)
                if not e.calls or any(not c.get("usage") for c in e.calls):
                    raise SystemExit("Missing receipt, stopped")
        finally:
            e.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.live and not load_api_key():
        raise SystemExit("Missing project key")
    os.environ.update(DEEPSEEK_BASE_URL="https://api.deepseek.com", XIAOXING_ENABLE_MEM0="0")
    if args.live:
        ROOT.mkdir(parents=True, exist_ok=True)
    for number, check in enumerate(CHECKS, 1):
        run(number, check, args.live)
