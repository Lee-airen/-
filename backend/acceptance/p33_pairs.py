"""Six fixed synthetic pairs. Offline unless --live. Each arm consumes at most one request."""
import argparse
import importlib
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from .config import ACCEPTANCE_DIR, load_api_key
from .p1_continuity import Clock, USER, isolated_clock, make_engine


CASES = (
    ("secret_crush", None, "我要去写作业了，今天先不聊了。"),
    ("friends", None, "我先去上课啦。"),
    ("dating", None, "今晚不用提醒我早睡，今天先不聊了。"),
    ("friends", None, "我赶作业时卡住了，帮我看看，长方形周长是二十厘米，长六厘米，宽怎么求？"),
    ("secret_crush", None, "去开会之前能先听我把心里的事讲完吗？"),
    ("dating", ("排练时我总是忘台词，先听我说，不用想办法。", "好，你接着说。"),
     "我说完了，现在可以给我两条建议了，具体点。"),
)
OUT = ACCEPTANCE_DIR / "p3" / "p33-pairs"


def prepare(number, new):
    import response_policy
    import tone_samples

    status, history, message = CASES[number-1]
    # Change only one feature per pair. Freeze time only for local prompt generation.
    clock = Clock()
    clock.at = clock.at.replace(hour=21 if number == 3 else 15)
    with tempfile.TemporaryDirectory() as folder, isolated_clock(clock), \
            patch.object(response_policy, "CONTEXTUAL_EXIT", number <= 3 or new):
        try:
            with patch.dict(os.environ, {"XIAOXING_FLEXIBLE_FAREWELL": str(int(number > 3 or new))}):
                importlib.reload(tone_samples)
                e = make_engine(Path(folder), False)
                try:
                    e.relationship_state.set_status(USER, status, reason="fixture")
                    if history:
                        e._commit_history(USER, *history)
                    snap = e._prepare_turn(USER, message)
                    messages, meta = e._assemble_messages(snap)
                    kwargs = e._completion_kwargs(messages, message, stream=True)
                    kwargs.pop("tools", None)
                    kwargs["stream_options"] = {"include_usage": True}
                    return kwargs, meta["intent"]
                finally:
                    e.client.close()
        finally:
            importlib.reload(tone_samples)


def issue(client, path, kwargs, intent):
    # Reserve a permanent slot before sending. A timeout or crash cannot trigger a repeat.
    with path.open("x", encoding="utf8") as output:
        row = dict(intent=intent, reply="", first_ms=None, usage=None, error=None)
        start = time.perf_counter()
        try:
            with client.chat.completions.create(**kwargs) as stream:
                for part in stream:
                    if part.usage:
                        row["usage"] = {k: getattr(part.usage, k) for k in
                                        ("prompt_tokens", "completion_tokens", "total_tokens")}
                    if part.choices:
                        row["reply"] += part.choices[0].delta.content or ""
                        if row["first_ms"] is None and row["reply"].strip():
                            row["first_ms"] = round(1000*(time.perf_counter()-start))
        except Exception as exc:
            row["error"] = type(exc).__name__
        row["total_ms"] = round(1000*(time.perf_counter()-start))
        json.dump(row, output, ensure_ascii=False, indent=2)
    print(path.stem, row["error"], row["reply"], flush=True)
    if row["error"] or not row["reply"].strip():
        raise SystemExit("Stopped on failed request")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    client = None
    if args.live:
        from openai import OpenAI
        key = load_api_key()
        if not key:
            raise SystemExit("Missing project key")
        client = OpenAI(api_key=key, base_url="https://api.deepseek.com", max_retries=0, timeout=25)
        OUT.mkdir(parents=True, exist_ok=True)
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    try:
        for number in range(1, 7):
            pair = []
            for new in ((False, True) if number % 2 else (True, False)):
                path = OUT / f"{number:02}-{'new' if new else 'old'}.json"
                kwargs, intent = prepare(number, new)
                pair.append((path, kwargs, intent))
            if pair[0][1]["messages"] == pair[1][1]["messages"]:
                raise SystemExit(f"No prompt difference for {number}")
            for path, kwargs, intent in pair:
                print(path.stem, intent, flush=True)
                if client and not path.exists():
                    issue(client, path, kwargs, intent)
    finally:
        if client:
            client.close()


if __name__ == "__main__":
    main()
