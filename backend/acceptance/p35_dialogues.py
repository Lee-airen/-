"""Isolated open trajectories. Resume only clean receipts. No real user data or model tools."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .p35_rollback import export_b, OUT, ROOT
from .p35_story import BLIND, scenario


def guard(client, output, live, cap=130):
    original = client.chat.completions.create
    client.max_retries = 0

    def create(**kwargs):
        if live:
            for i in range(1, cap+1):
                try:
                    (output/f"call-{i:03}.lock").touch(exist_ok=False)
                    break
                except FileExistsError:
                    continue
            else:
                raise RuntimeError("Budget exhausted")
        return original(**kwargs)

    client.chat.completions.create = create


def trajectory(index, version, output, live, fixture=scenario, cap=130):
    status, group, _, texts = fixture(index)
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock):
        def start():
            engine = make_engine(Path(tmp), live)
            guard(engine.client, output, live, cap)
            engine._store_memory_async = lambda *args: None
            return engine
        e = start()
        try:
            e.relationship_state.set_status(USER, status, reason="fixture")
            for n, text in enumerate(texts, 1):
                clock.at += timedelta(minutes=2)
                if n == 4:
                    clock.at += timedelta(days=8 if group == 3 else 1)
                    e.client.close()
                    e = start()
                path = output/f"{index:02}-{version}-{n}.json"
                if path.exists():
                    saved = json.loads(path.read_text(encoding="utf8"))
                    if saved["message"] != text or not saved["ok"]:
                        raise ValueError("Review incomplete run before resuming")
                    e._build_messages(USER, text)
                    e._commit_history(USER, text, saved["reply"], source="fallback" if saved["diag"]["fallback"] else None)
                    e._store_memory_sync(USER, text, saved["reply"])
                    continue
                e.calls.clear()
                with path.open("x",encoding="utf8") as f:
                    started = time.perf_counter()
                    first, reply, error = None, "", None
                    try:
                        for piece in e.chat_stream(USER, text):
                            if first is None and piece.strip():
                                first = time.perf_counter()-started
                            reply += piece
                    except Exception as exc:
                        error = type(exc).__name__
                    ms = round(1000*(time.perf_counter()-started))
                    last = e._get_history(USER)[-1] if e._get_history(USER) else {}
                    ok = bool(reply and not error and last.get("content") == reply
                              and status == e.relationship_state.get_status(USER))
                    row = dict(message=text, reply=reply, ok=ok, error=error, calls=e.calls,
                               diag=e._turn_diag.get(USER,{}), total_ms=ms,
                               first_ms=round(1000*first) if first else None)
                    json.dump(row, f, ensure_ascii=False)
                if not ok or (live and (not e.calls or not e.calls[-1].get("usage"))):
                    raise RuntimeError(f"Check receipt {path.name}")
        finally:
            e.client.close()


def run(live, *, round_two=False):
    from .config import load_api_key
    key = load_api_key() if live else "offline"
    if not key:
        raise SystemExit("Missing project key")
    env = dict(os.environ, DEEPSEEK_API_KEY=key, DEEPSEEK_BASE_URL="https://api.deepseek.com",
               XIAOXING_ENABLE_MEM0="0", PYTHONUTF8="1")
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        output = (OUT/"round02"/"dialogues" if round_two else OUT/"dialogues") if live else folder/"offline"
        output.mkdir(parents=True, exist_ok=not round_two)
        base = export_b(folder)
        for name in ("p35_rollback", "p3_baseline", "p35_story", "p35_dialogues"):
            shutil.copyfile(Path(__file__).with_name(name+".py"), base/"acceptance"/(name+".py"))
        module = "p35_dialogues"
        if round_two:
            module = "p35_round02"
            shutil.copyfile(Path(__file__).with_name(module+".py"), base/"acceptance"/(module+".py"))
        def worker(index):
            arms = ("BC" if index % 2 else "CB") if round_two or index in BLIND else "C"
            for version in arms:
                source = base if version=="B" else ROOT/"backend"
                args = [sys.executable,"-B","-m","acceptance."+module,"--job",str(index),
                        "--version",version,"--output",str(output)]
                if live:
                    args.append("--live")
                subprocess.run(args, cwd=source, env=env, check=True)
            print("finished",index,flush=True)
        size = 6 if round_two else 3
        with ThreadPoolExecutor(size) as pool:
            for i in range(1,7 if round_two else 13,size):
                list(pool.map(worker,range(i,i+size)))
        print("turns",len(list(output.glob("*.json"))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--job",type=int)
    parser.add_argument("--version",choices=("B","C"))
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if args.job:
        trajectory(args.job,args.version,args.output,args.live)
    else:
        run(args.live)
