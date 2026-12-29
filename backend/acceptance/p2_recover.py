"""Retry only invalid synthetic P1 trajectories, keeping the original failures for audit."""
import argparse
import hashlib
import json
import shutil
from pathlib import Path

from .config import BACKEND_DIR, ACCEPTANCE_DIR
from . import p1_continuity
from .p1_report import read_suite


def recover(source, target):
    root = ACCEPTANCE_DIR/"p1"
    if not all(s.replace("_","").isalnum() for s in (source, target)):
        raise ValueError("Invalid tag")
    src, dest = root/source,root/target
    meta = json.loads((src/"manifest.json").read_text())
    digest = hashlib.sha256()
    for p in sorted(BACKEND_DIR.glob("*.py")) + [Path(p1_continuity.__file__)]:
        digest.update(p.read_bytes())
    if not meta["live"] or meta["fingerprint"] != digest.hexdigest():
        raise ValueError("Different version")
    dest.mkdir()
    for f in ("manifest.json","suites.json"):
        shutil.copyfile(src/f,dest/f)
    for name in meta["names"]:
        f = src/(name+".json")
        rows = json.loads(f.read_text(encoding="utf8"))["turns"]
        if any(t.get("error") or any(c.get("failure") for c in t["calls"]) for t in rows):
            print("Retry",name,flush=True)
            result = p1_continuity.trajectory((name,True))
            (dest/f.name).write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
            if any(t.get("error") or any(c.get("failure") for c in t["calls"]) for t in result["turns"]):
                raise SystemExit("Retry unsuccessful, stop this batch")
        else:
            shutil.copyfile(f,dest/f.name)
    read_suite(dest)
    print("All trajectories complete")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("target")
    recover(**vars(parser.parse_args()))
