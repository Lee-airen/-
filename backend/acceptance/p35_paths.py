"""Offline end-to-end replay of saved final answers; inject identical errors on retry."""
from collections import Counter
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from .p1_continuity import Clock, isolated_clock, make_engine
from .p35_audit import audit
from .p35_memory import DECOYS
from .p35_rollback import OUT


def load(name):
    if name.startswith("v"):
        folder = "memory-v2"
    elif name.startswith("5"):
        folder = "extension"
    else:
        folder = "dialogues"
    return json.loads((OUT/folder/(name+".json")).read_text(encoding="utf8"))


def seed(e, name, saved, uid):
    if name.startswith("v"):
        slot = saved["slot"]
        seed = dict(DECOYS)
        if not saved["known"]:
            seed[slot] = saved["value"]
        db = e.memory_manager
        db.store_llm_facts(uid, [dict(slot=s,value=v) for s,v in seed.items()])
        if saved["known"]:
            old = next(f for f in db.get_all_memories(uid) if f["slot"] == slot)
            assert db.edit_memory(uid, old["id"], old["edit_version"], saved["value"], "corrected")["status"] == "ok"
        return saved["question"], 90
    if name.startswith("5"):
        from .p35_extension import PAIRS
        prior, text = PAIRS[4][int(name[1] == "b")]
        e._commit_history(uid, prior, "好。")
        return text, 8
    from .p35_story import scenario
    status = scenario(int(name[:2]))[0]
    e.relationship_state.set_status(uid, status, reason="fixture")
    for index in range(1,4):
        previous = load(name[:-1]+str(index))
        e._commit_history(uid, previous["message"], previous["reply"])
    return saved["message"], 8


def simulate(e, name, stream, saved, clock):
    uid = f"{name}-{stream}"
    clock.at = Clock().at
    question, gap = seed(e, name, saved, uid)
    clock.at += timedelta(days=gap)
    draft = saved["reply"]

    def generate(**kwargs):
        if kwargs.get("stream"):
            return (SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=c))])
                    for c in draft)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=draft))])

    with patch.object(e.client.chat.completions, "create", side_effect=generate) as call:
        reply = "".join(e.chat_stream(uid, question)) if stream else e.chat(uid, question)
    final = e._get_history(uid)[-1]
    assert reply and reply == final["content"] and 1 <= call.call_count <= 2, uid
    return dict(id=name, stream=stream, calls=call.call_count, fallback=final.get("source")=="fallback",
                changed=re.sub(r"s+", "", draft) != re.sub(r"s+", "", reply), reply=reply)


def main():
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    results = []
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock), patch("chat_engine.select_recall_fact", return_value=None):
        e = make_engine(Path(tmp),False)
        e._store_memory_async = lambda *args: None
        try:
            for row in audit():
                saved = load(row["id"])
                for stream in (False, True):
                    result = simulate(e, row["id"], stream, saved, clock)
                    result["flagged"] = bool(row["codes"])
                    results.append(result)
        finally:
            e.client.close()
    (OUT/"offline-paths.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf8")
    print("flagged,changed,calls,fallback",Counter((r["flagged"],r["changed"],r["calls"],r["fallback"]) for r in results))
    mismatch = [(r["id"],r["stream"]) for r in results if r["changed"] != r["flagged"]]
    if mismatch or len(results) != 232:
        raise AssertionError(mismatch)


if __name__ == "__main__":
    main()
