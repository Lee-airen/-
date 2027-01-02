"""Rehearse B and a feature-disabled C against copies of synthetic post-edit state."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from .p3_baseline import BASE, DIGEST, PATCH, ROOT

OUT = ROOT / "acceptance/p3/p35"
SWITCHES = ("CHECK_EPISODES", "CHECK_REUNION", "FOLLOWUPS", "DISCUSSION", "REPLY_LENGTH", "CHECK_ADVICE",
            "CHECK_PROPOSALS", "CONTEXTUAL_EXIT", "FLEXIBLE_FAREWELL", "REQUEST_SCOPE", "FOCUSED_RECALL")


def export_b(folder):
    patch = PATCH.read_bytes()
    if hashlib.sha256(patch).hexdigest() != DIGEST:
        raise ValueError("B patch changed")
    archive = subprocess.check_output(["git", "archive", "--format=zip", BASE, "backend"], cwd=ROOT)
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        files.extractall(folder)
    subprocess.run(["git", "apply", "--include=backend/*", "-"], input=patch,
                   cwd=folder, check=True)
    return folder / "backend"


def seed(folder):
    from .p1_continuity import make_engine
    e = make_engine(folder, False)
    try:
        uid = "synthetic"
        e._store_memory_sync(uid, "我住在桐乡", "好")
        e._store_memory_sync(uid, "我喜欢织毯", "好")
        facts = {f["slot"]: f for f in e.get_memories(uid)}
        place = facts["location"]
        assert e.edit_memory(uid, place["id"], place["edit_version"], "海宁", "corrected")["status"] == "ok"
        assert e.delete_memory(uid, facts["hobby"]["id"])["status"] == "ok"
        e._commit_history(uid, "别再问我的试音了", "好。")
        e.clear_history(uid)
        assert e._commit_assistant_history(uid, "模拟问候", source="proactive",
                                           delivery=dict(last_sent_date="2027-01-01", last_sent_ts=1798761600,
                                                         message_id="synthetic-receipt"))
    finally:
        e.client.close()


PROBE = """
import json, sys
from pathlib import Path
from acceptance.p1_continuity import make_engine
from response_policy import paused_topics
uid = "synthetic"
e = make_engine(Path(sys.argv[1]), False)
db = e.memory_manager
def paused():
    return "试音" in (e.pending_topics(uid) if hasattr(e,"pending_topics") else paused_topics(e._get_history(uid)))
r = dict(location=db.get_slot_value(uid, "location"), paused=paused(),
         receipt=e.delivery_state(uid).get("message_id")=="synthetic-receipt")
db.store_llm_facts(uid, [dict(slot="hobby",value="织毯"),dict(slot="location",value="桐乡")])
r.update(deleted_absent=db.get_slot_value(uid,"hobby") is None,
         correction_retained=db.get_slot_value(uid,"location")=="海宁")
e._commit_history(uid, "你好", "你好")
e.client.close()
data=json.loads((Path(sys.argv[1])/"histories.json").read_text(encoding="utf8"))
r["pause_persisted"]="试音" in data.get("topic_pauses",{}).get(uid,[])
print(json.dumps(r,ensure_ascii=False))
"""


def main():
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        base = export_b(folder)
        seed(folder / "initial")
        results = {}
        for key, source in (("B", base), ("C-disabled", ROOT / "backend")):
            copy = shutil.copytree(folder/"initial", folder/key)
            env = dict(os.environ, PYTHONUTF8="1", DEEPSEEK_API_KEY="offline-test")
            env.pop("PYTHONPATH", None)
            env.update({"XIAOXING_"+name:"0" for name in SWITCHES})
            output = subprocess.check_output([sys.executable, "-B", "-c", PROBE, str(copy)],
                                             cwd=source, env=env, encoding="utf8")
            results[key] = json.loads(output.splitlines()[-1])
        OUT.mkdir(parents=True, exist_ok=True)
        report = json.dumps(results, ensure_ascii=False, indent=2)
        print(report)
        (OUT/"rollback.json").write_text(report, encoding="utf8")
        assert all(results["C-disabled"].values()) and results["C-disabled"]["location"] == "海宁"


if __name__ == "__main__":
    main()
