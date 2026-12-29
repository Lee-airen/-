"""Local aggregates. Never emit messages, prompts or API keys."""
import argparse
import json
import math
import statistics
from collections import Counter
from datetime import timedelta
from functools import partial
from tempfile import TemporaryDirectory
from unittest.mock import patch

from .p2_eval import ROOT, fixtures, digest, Clock, USER, isolated_clock, DECOYS, summarize


def read(tag, suite):
    if suite not in ("write","story","query","sealed","sealed2") or not tag.replace("-", "").replace("_", "").isalnum():
        raise ValueError("Invalid suite or tag")
    path = ROOT/tag/suite
    meta = json.loads((path/"manifest.json").read_text())
    if meta["items"] != digest(fixtures(suite)):
        raise ValueError("Changed inputs")
    rows = [json.loads((path/f"{i:03}.json").read_text(encoding="utf8")) for i in range(meta["count"])]
    if [r["index"] for r in rows] != list(range(meta["count"])):
        raise ValueError("Changed order")
    return rows


def latency(values):
    if not values:
        return None
    return [round(statistics.median(values),3), round(sorted(values)[math.ceil(len(values)*.95)-1],3)]


def ranks(rows):
    for category in ("direct","synonym","indirect"):
        subset = [r for r in rows if r["mode"] == category]
        places = [r["rank"] for r in subset if r["rank"]]
        print(category, [sum(i <= k for i in places) for k in (1,3,8)],
              round(sum(1/i for i in places)/len(subset),3))


def verify_retention(rows):
    """Replay the captured validated model outputs through a real save, clock move and reload."""
    from memory_manager import MemoryManager
    clock = Clock()
    expected = {}
    with isolated_clock(clock), TemporaryDirectory() as folder:
        db = MemoryManager(folder,False)
        for r in rows:
            if not r["hit"] or r["slot"] in {"recent_event","agreement"}:
                continue
            uid = str(r["index"])
            db.store_facts(uid,[dict(role="user",content=r["message"])])
            db.store_llm_facts(uid,r["extracted"],raw=r["message"])
            before = db.get_all_memories(uid)
            if [(f["slot"],f["value"]) for f in before] != [(f["slot"],f["value"]) for f in r["facts"]]:
                raise ValueError("Replayed outcome changed at "+uid)
            expected[uid] = [(f["id"],f["slot"],f["value"]) for f in before]
        clock.at += timedelta(days=90)
        db = MemoryManager(folder,False)
        lost = [uid for uid, pairs in expected.items() if pairs !=
                [(f["id"],f["slot"],f["value"]) for f in db.get_all_memories(uid)]]
        print("90 days",len(expected),"lost",lost)


def compare():
    """Use the identical stored targets, clock, distractions and scoring for each expansion."""
    from memory_manager import MemoryManager
    from memory_intent import question_slots
    for mode, detect in [("legacy",lambda _:set()),("categories", partial(question_slots,indirect=False)),
                         ("situations",question_slots)]:
        clock = Clock()
        rows = []
        with isolated_clock(clock), TemporaryDirectory() as folder, patch("memory_manager.question_slots",detect):
            db = MemoryManager(folder,False)
            for i,(slot,value,kind,query) in enumerate(fixtures("query")):
                if not slot:
                    continue
                db.store_llm_facts(str(i),[dict(slot=k,value=v) for k,v in {**DECOYS,slot:value}.items()])
            clock.at += timedelta(days=90)
            for i,(slot,value,kind,query) in enumerate(fixtures("query")):
                if slot:
                    target = next(f["memory"] for f in db.get_all_memories(str(i)) if f["slot"]==slot)
                    ranked = db.retrieve(str(i),query,8)
                    rows.append(dict(mode=kind,rank=ranked.index(target)+1 if target in ranked else None))
        print(mode)
        ranks(rows)


def report(tag, suite):
    rows = read(tag,suite)
    turns = [t for row in rows for t in row.get("turns",[row])]
    calls = [c for t in turns for c in t["calls"]]
    print(tag,suite,summarize(suite,rows))
    print("first/total ms",latency([c["first_ms"] for c in calls if "first_ms" in c]),
          latency([c["ms"] for c in calls if "ms" in c]),"retried",sum(bool(t.get("retried")) for t in turns),
          "missing usage",sum(not c.get("usage") for c in calls))
    if suite=="write":
        print("private outside blocker",[r["index"] for r in rows if r["slot"]=="private" and not r["blocked"]])
        hits = Counter(r["message"] for r in rows if r["hit"])
        print("hits per positive", Counter(hits[text] for _,label,text,n in fixtures("write") if label and n==1))
        print("missed",sorted({r["index"]//3 for r in rows if r["label"] and not r["hit"]}))
    if suite=="query":
        ranks(rows)
        print("retrieval ms",latency([r["retrieval_ms"] for r in rows]))
        print("review",[r["index"] for r in rows if r["value"] and not r["contains"] or r["extra"]])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("tag")
    parser.add_argument("suites",nargs="*")
    args=parser.parse_args()
    if args.tag=="retention-check":
        verify_retention(read(args.suites[0],"write"))
    elif args.tag=="compare":
        compare()
    else:
        for suite in args.suites:
            report(args.tag,suite)
