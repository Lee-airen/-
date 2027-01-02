"""Offline only: exercise the current streaming path using past synthetic drafts."""
from collections import Counter
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from .p1_continuity import Clock, isolated_clock, make_engine
from .p35_memory import DECOYS
from .p35_rollback import OUT


def run():
    from datetime import timedelta
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    rows = json.loads((OUT/"memory-state.json").read_text(encoding="utf8"))
    clock, results = Clock(), []
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock), patch("chat_engine.select_recall_fact", return_value=None):
        engine = make_engine(Path(tmp), False)
        engine._store_memory_async = lambda *args: None
        try:
            db = engine.memory_manager
            for row in rows:
                name = row["id"]
                seed = dict(DECOYS)
                if "value" in row and not row["known"]:
                    seed[row["slot"]] = row["value"]
                db.store_llm_facts(name, [dict(slot=k,value=v) for k,v in seed.items()])
                if row.get("known"):
                    old = next(r for r in db.get_all_memories(name) if r["slot"] == row["slot"])
                    assert db.edit_memory(name,old["id"],old["edit_version"],row["value"],"corrected")["status"] == "ok"
            clock.at += timedelta(days=90)
            for row in rows:
                name = row["id"]
                if "value" not in row:
                    engine._build_messages(name,row["query"])
                    meta = engine._turn_meta[name]
                    assert not meta["recall_target"]
                    selected = meta["memory_context"]["selected"]
                    assert not selected, (name, [f["slot"] for f in selected])
                    results.append(dict(name=name, control=True, selected=[r["slot"] for r in selected]))
                    continue
                saved = json.loads((OUT/"memory"/(name+".json")).read_text(encoding="utf8"))
                def mock(**kwargs):
                    part = SimpleNamespace(content=saved["reply"])
                    item = SimpleNamespace(choices=[SimpleNamespace(message=part,delta=part)])
                    return iter([item]) if kwargs.get("stream") else item
                engine.client.chat.completions.create = mock
                reply = "".join(engine.chat_stream(name, row["query"]))
                diag = engine._turn_diag[name]
                assert engine._get_history(name)[-1]["content"] == reply
                results.append(dict(name=name, known=row["known"], reply=reply,
                                    target=engine._turn_meta[name]["recall_target"], **diag))
        finally:
            engine.client.close()
    (OUT/"replay.json").write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf8")
    print(Counter((r.get("known"),r.get("retried"),r.get("fallback")) for r in results))
    print("control selections", [(r["name"],r["selected"]) for r in results if r.get("selected")])
    print("no target", [r["name"] for r in results if not r.get("control") and not r["target"]])


if __name__ == "__main__":
    run()
