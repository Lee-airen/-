"""Offline regression by default. --live uses only the synthetic suites."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor

from .config import ACCEPTANCE_DIR, BACKEND_DIR, PROJECT_ROOT, load_api_key
from .p1_continuity import run
from .p1_report import report
from .runner import run_acceptance


def offline():
    for args in (["unittest", "discover", "-s", "tests"], ["acceptance.runner", "--self-check"]):
        subprocess.run([sys.executable, "-B", "-m", *args], cwd=BACKEND_DIR, check=True)
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise RuntimeError("npm unavailable")
    subprocess.run([npm, "test"], cwd=PROJECT_ROOT/"frontend", check=True)


def suite(job):
    name, tag = job
    record = run_acceptance(suite=name, runs=1, tag=tag+"-"+name)
    summary = record["summary"]
    print(name, summary["pass"], summary["fail"], summary["manual"], flush=True)
    return dict(name=name, id=record["run_id"], summary=summary, digest=record["test_set_hash"])


def live(tag, holdout):
    if not tag or not tag.replace("_", "").replace("-", "").isalnum():
        raise ValueError("Provide a fresh --tag")
    if not load_api_key():
        raise RuntimeError("Missing DEEPSEEK_API_KEY")
    os.environ.update(XIAOXING_ENABLE_MEM0="0", DEEPSEEK_BASE_URL="https://api.deepseek.com")
    root = ACCEPTANCE_DIR/"p1"
    if holdout:
        run(root/tag, True, 3, holdout=True)
        return
    if any((root/t).exists() for t in (tag, tag+"_review")):
        raise FileExistsError(tag)
    names = ["fixed", "scene", "warmth", "memory", "continuity", "multiturn"]
    with ProcessPoolExecutor(3) as pool:
        results = pool.map(suite, [(name, tag) for name in names])
        run(root/tag, True, 2)
        records = list(results)
    (root/tag/"suites.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf8")
    baseline = root/"baseline_v2"
    if baseline.is_dir():
        report(baseline, root/(tag+"_review"), root/tag)
    else:
        report(root/tag, root/(tag+"_review"))
    if any(r["summary"]["fail"] or r["summary"]["error_turns"] for r in records):
        raise SystemExit("Review required. See suites.json and the individual run reports.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--tag")
    parser.add_argument("--holdout", action="store_true")
    args = parser.parse_args()
    if args.live:
        live(args.tag, args.holdout)
    elif args.holdout or args.tag:
        parser.error("--holdout and --tag require --live")
    else:
        offline()
