"""P2 independent synthetic suites. No real history, no network without --live."""
import argparse
import hashlib
import json
import os
import sys
import time
import tempfile
from threading import Timer
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack, redirect_stdout
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from .config import ACCEPTANCE_DIR, BACKEND_DIR, git_commit, load_api_key
from .p1_continuity import Clock, START, USER, isolated_clock, make_engine, turn
from .p2_cases import queries, writes, STATES, STORIES, story

ROOT = ACCEPTANCE_DIR / "p2"
SEAL = "dc8d2c9c5774286b695c132097633d960d09b90bc5684a775a65388358a5bb5c"
SEAL2 = "dfe4a9dcba9d5f2d53ff98a59365cd01dc977f3237aac4d62ea8cbc8f490927c"
DECOYS = {"hobby":"打手球", "dislike":"芦笋", "job":"装帧师", "school":"气象学",
          "goal":"学会冰岛语", "pet":"鹦鹉鱼"}


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def fixtures(suite):
    if suite == "write":
        return [(slot, label, text, n) for slot, label, text in writes()
                for n in range(1, 2 if slot == "private" else 4)]
    if suite == "query":
        return queries()
    if suite == "story":
        return [(state, script, a, b) for i, data in enumerate(STORIES)
                for state, script in [story(i, data)] for a, _, _, b in [data]]
    if suite not in ("sealed","sealed2"):
        raise ValueError(suite)
    raw = (ROOT/(suite+".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != (SEAL if suite=="sealed" else SEAL2):
        raise ValueError("Holdout changed")
    return [(STATES[i%3], list(zip((0,0,1,1,7,30,30,90), row[:6]+row[7:9])), row[6], row[9])
            for i, row in enumerate(json.loads(raw))]


def check_write(engine, item):
    from fact_extractor import memory_extraction_candidate
    from memory_privacy import blocked
    slot, label, text, repeat = item
    gate = memory_extraction_candidate(text)
    db = engine.memory_manager
    db.store_facts(USER, [dict(role="user",content=text)])
    rules = db.get_all_memories(USER)
    outputs = []
    if gate and not blocked(text) and slot != "private":
        outputs = engine._extract_memories_with_llm(USER, text)
        db.store_llm_facts(USER, outputs, raw=text, epoch=db.epoch(USER))
    final = db.get_all_memories(USER)
    hit = any(slot == r["slot"] and all(w in r["value"] for w in label.split()) for r in final)
    return dict(slot=slot, label=label, message=text, repeat=repeat, gate=gate, blocked=blocked(text),
                rules=rules, extracted=outputs, facts=final, hit=hit, calls=engine.calls)


def check_query(engine, item, clock):
    slot, value, mode, text = item
    seed = dict(DECOYS)
    if slot:
        seed[slot] = value
    db = engine.memory_manager
    for category, content in seed.items():
        db.store_llm_facts(USER, [dict(slot=category, value=content)], raw="")
    clock.at += timedelta(days=90)
    assert not engine._get_history(USER) and not engine._summary_store.get(USER)
    facts = db.get_all_memories(USER)
    assert len(facts) == len(seed)
    begin = time.perf_counter()
    ranked = db.retrieve(USER, text, limit=8)
    retrieval_ms = (time.perf_counter()-begin)*1000
    target = next((r for r in facts if r["slot"] == slot and r["value"] == value), None)
    if slot and not target:
        raise ValueError("Missing fixture")
    rank = next((i for i,m in enumerate(ranked,1) if target and m == target["memory"]), None)
    # D group: keep the real production prompt but no incidental recall or post-turn extraction.
    engine._store_memory_async = lambda *args: None
    with patch("chat_engine.select_recall_fact", return_value=None):
        row = turn(engine, clock, text, True)
    ctx = engine._turn_meta[USER]["memory_context"]
    selected = [f["value"] for f in ctx["selected"]]
    return dict(slot=slot, value=value, mode=mode, target_id=target and target["id"],
                rank=rank, ranked=ranked, retrieval_ms=round(retrieval_ms,3), selected_values=selected,
                contains=bool(value and (value[2:] if slot=="goal" else value) in row["reply"]), extra=[v for v in seed.values()
                if v != value and v in row["reply"]], **row)


def check_story(build, item, clock):
    state, script, first, last = item
    engine = build()
    engine.relationship_state.set_status(USER, state, reason="fixture")
    rows = []
    for i, (day, msg) in enumerate(script):
        clock.at = START + timedelta(days=day, minutes=i)
        if i and day != script[i-1][0]:
            engine = build()
        begin = time.perf_counter()
        row = turn(engine, clock, msg, i%3 != 2)
        row["wall_ms"] = round((time.perf_counter()-begin)*1000, 1)
        rows.append(row)
    return dict(state=state, first=first, last=last, turns=rows)


def worker(job):
    suite, index, item, live = job
    clock = Clock()
    with tempfile.TemporaryDirectory(prefix="p2-") as folder, patch.dict(os.environ, {
        "XIAOXING_ENABLE_MEM0":"0", "DEEPSEEK_BASE_URL":"https://api.deepseek.com"
    }), isolated_clock(clock), ExitStack() as stack, redirect_stdout(StringIO()):
        def build():
            e = make_engine(Path(folder), live)
            stack.callback(e.client.close)
            original = e.client.chat.completions.create
            def observed(**kwargs):
                start = time.perf_counter()
                result = original(**kwargs)
                call = e.calls[-1]
                call["messages"] = kwargs["messages"]
                if not kwargs.get("stream"):
                    call["raw"] = result.choices[0].message.content
                    call["ms"] = round((time.perf_counter()-start)*1000, 1)
                    return result
                def measure():
                    for chunk in result:
                        if chunk.choices and chunk.choices[0].delta.content:
                            call.setdefault("first_ms",round((time.perf_counter()-start)*1000,1))
                            call["raw"] = call.get("raw","")+chunk.choices[0].delta.content
                        yield chunk
                    call["ms"] = round((time.perf_counter()-start)*1000,1)
                return measure()
            e.client.chat.completions.create = observed
            return e
        if suite == "write":
            result = check_write(build(), item)
        elif suite == "query":
            result = check_query(build(), item, clock)
        else:
            result = check_story(build, item, clock)
    return dict(index=index, **result)


def summarize(suite, rows):
    stats = Counter()
    for r in rows:
        for turn_row in r.get("turns",[r]):
            stats["calls"] += len(turn_row["calls"])
            stats["errors"] += int(bool(turn_row.get("error"))) + sum("failure" in c for c in turn_row["calls"])
            stats["fallback"] += int(bool(turn_row.get("fallback")))
            stats["tokens"] += sum((c.get("usage") or {}).get("total_tokens") or 0 for c in turn_row["calls"])
        if suite == "write":
            stats["positive"] += bool(r["label"])
            stats["hit"] += r["hit"]
            stats["stored"] += len(r["facts"])
            stats["negative_writes"] += not r["label"] and bool(r["facts"])
            stats["private_errors"] += r["slot"] == "private" and bool(r["calls"] or r["facts"] or r["gate"])
            stats["private_unblocked"] += r["slot"] == "private" and not r["blocked"]
        elif suite == "query":
            mode = r["mode"]
            stats[mode+"_n"] += 1
            stats[mode+"_top3"] += 0 < (r["rank"] or 100) <= 3
            stats[mode+"_selected"] += bool(r["value"] in r["selected_values"])
            stats[mode+"_contains"] += r["contains"]
            stats[mode+"_extra"] += bool(r["extra"])
        else:
            stats["old_recall"] += r["first"] in r["turns"][-3]["reply"]
            stats["updated"] += r["last"] in r["turns"][-1]["reply"]
            interests = [m for m in r["turns"][-1]["before"]["memories"] if m.startswith("喜好：")]
            stats["retained"] += any(r["last"] in m for m in interests)
            stats["stale_interests"] += any(r["first"] in m for m in interests)
            stats["unconfirmed_transitions"] += sum(t["after"]["relationship"] != r["state"]
                                                    for t in r["turns"])
    return dict(stats)


def guarded_worker(job):
    """Run only in a disposable pool process. API keepalives can defeat socket read timeouts."""
    if not job[-1]:
        return worker(job)
    def deadline():
        print("Synthetic request deadline",job[0],job[1],flush=True,file=sys.stderr)
        os._exit(124)
    timer = Timer(120 if job[0] in ("story","sealed","sealed2") else 45,deadline)
    timer.daemon = True
    timer.start()
    try:
        return worker(job)
    finally:
        timer.cancel()


def run(suite, tag, live=False, workers=1, resume=False, limit=None):
    if not tag.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Invalid run tag")
    if live and not load_api_key():
        raise RuntimeError("Missing DEEPSEEK_API_KEY")
    items = fixtures(suite)
    dest = ROOT/tag/suite
    dest.mkdir(parents=True, exist_ok=resume)
    path = dest/"manifest.json"
    code = sorted(BACKEND_DIR.glob("*.py")) + [Path(__file__),Path(__file__).with_name("p1_continuity.py")]
    meta = dict(suite=suite,live=live,items=digest(items),count=len(items),
                code=digest([hashlib.sha256(f.read_bytes()).hexdigest() for f in code]))
    if path.exists():
        stored = json.loads(path.read_text(encoding="utf8"))
        if any(stored[k]!=v for k,v in meta.items()):
            raise ValueError("Cannot mix code, fixtures or modes")
    else:
        path.write_text(json.dumps(dict(meta,version=git_commit()),indent=2),encoding="utf8")
    files = [dest/f"{i:03}.json" for i in range(len(items))]
    jobs = [(suite,i,item,live) for i,item in enumerate(items) if not files[i].exists()]
    if limit is not None:
        jobs = jobs[:limit]
    with ProcessPoolExecutor(workers) as pool:
        n = 0
        for offset in range(0,len(jobs),workers*2):
            futures = [pool.submit(guarded_worker,j) for j in jobs[offset:offset+workers*2]]
            failed = False
            for future in as_completed(futures):
                try:
                    row = future.result()
                except BrokenProcessPool:
                    unfinished = [i for _,i,_,_ in jobs[offset:offset+workers*2] if not files[i].exists()]
                    (dest/f"{time.time_ns()}.failure").write_text(json.dumps(
                        dict(reason="worker stopped", incomplete=unfinished)),encoding="utf8")
                    raise SystemExit("Worker stopped. Retry missing cases with --resume") from None
                n += 1
                path = files[row["index"]]
                if live and summarize(suite,[row])["errors"]:
                    failed = True
                    path = path.with_suffix(f".{time.time_ns()}.failure")
                tmp = Path(str(path)+".tmp")
                tmp.write_text(json.dumps(row,ensure_ascii=False,indent=2),encoding="utf8")
                tmp.replace(path)
                if n%20==0 or n==len(jobs):
                    print(suite,n,len(jobs),flush=True)
            if failed:
                raise SystemExit("Invalid API samples archived. Retry missing cases with --resume")
    if not all(f.exists() for f in files):
        print("Partial run, use --resume")
        return
    rows = [json.loads(f.read_text(encoding="utf8")) for f in files]
    summary = summarize(suite,rows)
    print(summary)
    (dest/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf8")
    if summary.get("errors") or summary.get("private_errors") or summary.get("private_unblocked"):
        raise SystemExit("Review invalid samples before comparing")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("suite",choices=("write","query","story","sealed","sealed2"))
    parser.add_argument("--tag",required=True)
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--workers",type=int,choices=range(1,9),default=2)
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--limit",type=int)
    run(**vars(parser.parse_args()))
