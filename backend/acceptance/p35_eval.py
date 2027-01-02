"""Offline paired state checks and opt-in first drafts. Keep prompts in temporary files."""
import argparse
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

from .p35_pairs import case


def prepare(path):
    from .p1_continuity import make_engine, Clock, USER, isolated_clock
    from response_policy import paused_topics
    clock = Clock()
    records = {}
    with isolated_clock(clock), tempfile.TemporaryDirectory() as data:
        engine = make_engine(Path(data), False)
        engine._store_memory_async = lambda *args: None
        try:
            for number in range(1, 29):
                for side in range(2):
                    item = case(number, side)
                    key = f"{number:02}{'ab'[side]}"
                    uid = USER + key
                    clock.at = Clock().at
                    engine.relationship_state.set_status(uid, item["status"], reason="fixture")
                    if item["history"]:
                        engine._commit_history(uid, *item["history"])
                    clock.at += timedelta(hours=item["gap"], seconds=30)
                    captured = []
                    def collect(**kw):
                        kw.pop("tools", None)
                        kw["stream"] = True
                        kw["stream_options"] = {"include_usage": True}
                        captured.append(kw)
                        from types import SimpleNamespace
                        part = SimpleNamespace(content="我听到了。")
                        return iter([SimpleNamespace(choices=[SimpleNamespace(delta=part)])])
                    engine.client.chat.completions.create = collect
                    reply = "".join(engine.chat_stream(uid, item["message"]))
                    history = engine._get_history(uid)
                    pending = (engine.pending_topics(uid) if hasattr(engine, "pending_topics")
                               else paused_topics(history))
                    expected = {9: ("考级",), 11: ("修琴",) if side else (),
                                12: ("航模",) if side else ("摄影",)}.get(number, ())
                    checks = dict(
                        pause=pending == expected,
                        relationship=engine.relationship_state.get_status(uid) == item["status"],
                        history=len(history) == len(item["history"])+2 and history[-1]["content"] == reply,
                        event=not engine.memory_manager.list_events(uid),
                        identity=not [r for r in engine.get_memories(uid) if r["slot"] != "year"],
                    )
                    meta = engine._turn_meta[uid]
                    records[key] = dict(checks=checks, intent=meta.get("intent"), pending=pending,
                                        kwargs=captured[0])
        finally:
            engine.client.close()
    path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf8")


def both():
    from .p35_rollback import export_b, ROOT
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        b = export_b(folder)
        for filename in ("p35_eval.py", "p35_pairs.py"):
            shutil.copyfile(Path(__file__).with_name(filename), b/"acceptance"/filename)
        result = {}
        for name, source in (("B", b), ("C", ROOT/"backend")):
            env = dict(os.environ, XIAOXING_ENABLE_MEM0="0", PYTHONUTF8="1", DEEPSEEK_API_KEY="offline-test")
            env.pop("PYTHONPATH", None)
            out = folder/f"{name}.json"
            subprocess.run([sys.executable, "-B", "-m", "acceptance.p35_eval", "--prepare", str(out)],
                           cwd=source, env=env, check=True)
            result[name] = json.loads(out.read_text(encoding="utf8"))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        return prepare(args.prepare)
    from .p35_rollback import OUT
    data = both()
    OUT.mkdir(parents=True, exist_ok=True)
    jobs = []
    state = {}
    for index, key in enumerate(data["C"]):
        for version in ("BC" if index % 2 == 0 else "CB"):
            record = data[version][key]
            kwargs = record.pop("kwargs")
            label = key + version
            record["prompt"] = hashlib.sha256(json.dumps(kwargs, sort_keys=True).encode()).hexdigest()
            jobs.append((label, kwargs, record["intent"]))
            state[label] = record
    for v in "BC":
        failures = {k:[c for c, passed in r["checks"].items() if not passed]
                    for k,r in state.items() if k.endswith(v) and not all(r["checks"].values())}
        print(v, "state failures", failures)
    (OUT/"pair-state-retest.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
    if failures or len(jobs) != 112:
        raise SystemExit("Resolve candidate state failures before live use")
    # Never repeat the original paid batch. Only new variant pairs and candidate
    # regressions on the four recorded misses may consume requests here.
    jobs = [(label, kw, intent) for label, kw, intent in jobs
            if int(label[:2]) > 24 or (label.endswith("C") and int(label[:2]) in (2, 4, 6, 10))]
    assert len(jobs) == 24
    if not args.live:
        return
    from .config import load_api_key
    from .p33_pairs import issue
    from openai import OpenAI
    key = load_api_key()
    if not key:
        raise SystemExit("Missing project key")
    output = OUT/"retest"
    output.mkdir(exist_ok=True)
    manifest = output/"manifest.json"
    if not manifest.exists():
        with manifest.open("x", encoding="utf8") as f:
            json.dump(state, f, ensure_ascii=False)
    if json.loads(manifest.read_text(encoding="utf8")) != state:
        raise SystemExit("Inputs changed; retain existing receipts and investigate")
    # One pair per worker, always issue its arms in order. Never retry a used slot.
    with OpenAI(api_key=key, base_url="https://api.deepseek.com", max_retries=0, timeout=30) as client:
        def pair(rows):
            for name, kwargs, intent in rows:
                path = output/(name+".json")
                if not path.exists():
                    issue(client, path, kwargs, intent)
        for start in range(0, len(jobs), 8):
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(pair, [jobs[n:n+2] for n in range(start, start+8, 2)]))


if __name__ == "__main__":
    main()
