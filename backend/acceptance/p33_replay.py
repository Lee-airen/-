"""Replay saved synthetic drafts, including repeated failure. Never call a provider."""
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .p33_context_pairs import CASES, OUT


def replay(number, enabled, stream):
    status, gap, history, text, _, _ = CASES[number - 1]
    name = f"{number:02}-{'new' if enabled else 'old'}"
    draft = json.loads((OUT / f"{name}.json").read_text(encoding="utf8"))
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock), patch.multiple(
            "turn_context", FOLLOWUPS=enabled, DISCUSSION=enabled, LENGTH=enabled,
            CHECK_ADVICE=True, CHECK_PROPOSALS=True):
        engine = make_engine(Path(tmp), False)
        try:
            engine._store_memory_async = lambda *args: None
            engine.relationship_state.set_status(USER, status, reason="fixture")
            for pair in history:
                engine._commit_history(USER, *pair)
                clock.at += timedelta(seconds=20)
            clock.at += timedelta(hours=gap)

            def create(**kwargs):
                if kwargs.get("stream"):
                    return (SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=ch))])
                            for ch in draft["reply"])
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=draft["reply"]))])

            with patch.object(engine.client.chat.completions, "create", side_effect=create) as mock:
                if stream:
                    reply = "".join(engine.chat_stream(USER, text, turn_id=name))
                else:
                    reply = engine.chat(USER, text, turn_id=name)
            meta = engine._turn_meta[USER]
            final = engine._get_history(USER)[-1]
            if (meta["intent"] or meta["reply_length"]) != draft["intent"]:
                raise AssertionError(f"Unexpected turn routing in {name}")
            return dict(case=name, stream=stream, attempts=mock.call_count,
                        fallback=final.get("source") == "fallback",
                        history_match=reply == final["content"], reply=reply)
        finally:
            engine.client.close()


def main():
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    rows = [replay(i, new, stream) for i in range(1, len(CASES)+1)
            for new in (False, True) for stream in (False, True)]
    report = OUT.parent / "p33-repair-replay.json"
    report.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf8")
    for row in rows:
        target = row["case"] in ("03-new", "12-new")
        if row["attempts"] != 1 + int(target) or row["fallback"] != target or not row["history_match"]:
            raise AssertionError(row)
        if target:
            print(row)
    print(len(rows), "passed")


if __name__ == "__main__":
    main()
