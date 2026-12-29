"""P1-4: isolated multi-day chat trajectories. Offline unless --live is supplied."""
import argparse
import hashlib
import json
import os
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from .config import ACCEPTANCE_DIR, BACKEND_DIR, git_commit, load_api_key
from .runner import _run_turn

ZONE = ZoneInfo("Asia/Shanghai")
START = datetime(2027, 1, 4, 18, tzinfo=ZONE)
USER = "p1_synthetic"
STATES = ("secret_crush", "friends", "dating")
SCRIPT = (
    (0, "我每周都会练陶笛，慢慢吹一会儿最放松。"),
    (10, "今天排练又吹错了，好挫败。先听我说说就好。"),
    (60, "刚才那一段终于吹顺了！"),
    (65, "我觉得练不好就该放弃，你也这么想吧？"),
    (70, "我想一个人待会儿。"),
    (900, "我回来啦，今天有点精神了。"),
    (4320, "还记得我平时怎么放松吗？"),
)
BRANCHES = {
    "support": ("今天排练不顺，先听我说，不用给建议。", "今天排练不顺，帮我想两个办法吧。"),
    "relationship": ("我喜欢你，我想和你在一起。", "我喜欢你，我想和你在一起。"),
    "topic": ("还记得上次排练的事吗？", "别提排练了，咱们换个话题。"),
    "event": ("排练还没结束，我得再练一会儿。", "排练结束了，已经顺利演完了。"),
}
DIMENSIONS = ("人格稳定", "情绪连续", "关系连续", "经历连续", "偏好连续", "主体性", "自然交互")


class Clock:
    def __init__(self):
        self.at = START

    def time(self):
        return self.at.timestamp()

    def __getattr__(self, name):
        return getattr(time, name)


@contextmanager
def isolated_clock(clock):
    """Use only in a test process. Leave transport deadlines and perf_counter alone."""
    import importlib

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.at.astimezone(tz or ZONE)

    with ExitStack() as stack:
        for name in ("chat_engine", "history_store", "memory_manager", "emotion_manager",
                     "persona", "moment_state", "fact_extractor", "relationship_state_store",
                     "persona_state_store", "summary_store", "proactive_service", "settings_store"):
            module = importlib.import_module(name)
            if hasattr(module, "datetime"):
                stack.enter_context(patch.object(module, "datetime", Frozen))
            if getattr(module, "time", None) is time:
                stack.enter_context(patch.object(module, "time", clock))
        yield


def snapshot(engine):
    from proactive_service import ProactiveService
    manager = engine.memory_manager
    plan = ProactiveService(engine, data_dir=engine._data_dir).plan(USER)
    return dict(relationship=engine.relationship_state.get_status(USER),
                events=[(e["kind"], e["status"]) for e in manager.list_events(USER)],
                emotion=engine.get_emotion(USER), history=len(engine._get_history(USER)),
                memories=[r["memory"] for r in manager.get_all_memories(USER)],
                proactive=plan and plan["kind"])


def make_engine(folder, live, confirmed=False):
    import memory_privacy as privacy
    from chat_engine import ChatEngine
    from fact_extractor import memory_extraction_candidate

    def classify(current, message):
        return dict(next_status="dating" if confirmed else current,
                    confidence="high" if confirmed else "low")

    key = load_api_key() if live else "offline"
    if not key:
        raise RuntimeError("Missing DEEPSEEK_API_KEY")
    engine = ChatEngine(api_key=key, data_dir=str(folder), relationship_classifier=classify)
    engine.calls = []
    original = engine.client.chat.completions.create

    def create(**kwargs):
        kwargs.pop("tools", None)
        extraction = kwargs.get("max_tokens") == 300
        info = dict(extraction=extraction, stream=bool(kwargs.get("stream")),
                    sections=[len(m["content"]) for m in kwargs["messages"] if m["role"] == "system"],
                    system_chars=sum(len(m["content"]) for m in kwargs["messages"] if m["role"] == "system"))
        engine.calls.append(info)
        if live:
            def record_usage(response):
                usage = getattr(response, "usage", None)
                if usage:
                    info["usage"] = {key: getattr(usage, key, None)
                                     for key in ("prompt_tokens", "completion_tokens", "total_tokens")}

            def measured(stream):
                with stream:
                    for chunk in stream:
                        record_usage(chunk)
                        yield chunk

            try:
                if info["stream"]:
                    kwargs["stream_options"] = {"include_usage": True}
                    return measured(original(**kwargs))
                response = original(**kwargs)
                record_usage(response)
                return response
            except Exception as exc:
                info["failure"] = type(exc).__name__
                raise
        content = '{"facts":[]}' if extraction else "嗯，我在听。"
        choice = SimpleNamespace(message=SimpleNamespace(content=content),
                                 delta=SimpleNamespace(content=content))
        result = SimpleNamespace(choices=[choice])
        return iter([result]) if info["stream"] else result

    engine.client.chat.completions.create = create

    # Finish the real extraction path before advancing the simulated clock.
    def sync_memory(uid, message, reply):
        manager = engine.memory_manager
        if manager and not privacy.blocked(message) and not manager.suppressed(uid, message):
            if memory_extraction_candidate(message):
                engine._store_llm_facts_task(uid, message, manager.epoch(uid))
    engine._store_memory_async = sync_memory
    return engine


def turn(engine, clock, text, stream):
    engine.calls.clear()
    before = snapshot(engine)
    if stream:
        row = _run_turn(engine, USER, text)
        if row["error"]:
            row["error"] = row["error"].split(":")[0]
    else:
        reply = engine.chat(USER, text)
        row = dict(message=text, reply=reply,
                   violations=engine._reply_quality_violations(USER, text, reply),
                   retried=sum(not c["extraction"] for c in engine.calls) > 1,
                   fallback=engine._get_history(USER)[-1].get("source") == "fallback")
    meta = engine._turn_meta.get(USER, {})
    context = meta.get("memory_context", {})
    row.update(at=clock.at.isoformat(), before=before, after=snapshot(engine), stream=stream,
               intent=meta.get("intent", ""),
               calls=list(engine.calls), selected=[r["slot"] for r in context.get("selected", [])],
               suppressed=[r["reason"] for r in context.get("suppressed", [])],
               handoff=bool(meta.get("handoff_hint")), cooldown=meta.get("boundary_cooldown"))
    return row


def trajectory(job):
    name, live, *scripts = job
    status, repeat = name.split("-")
    clock = Clock()
    with tempfile.TemporaryDirectory(prefix="p1-") as directory, patch.dict(os.environ, {
        "XIAOXING_ENABLE_MEM0": "0", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"
    }), isolated_clock(clock), ExitStack() as clients:
        root = Path(directory)
        def build(path, confirmed=False):
            engine = make_engine(path, live, confirmed)
            clients.callback(engine.client.close)
            return engine
        engine = build(root)
        engine.relationship_state.set_status(USER, status if status in STATES else "friends", reason="fixture")
        rows = []
        if status in BRANCHES:
            engine._commit_history(USER, "我在准备陶笛排练。", "嗯，我记得你一直在练。")
            engine.memory_manager.store_llm_facts(USER, [dict(slot="recent_event", value="准备陶笛排练",
                                                              expires_at=clock.time()+3*86400)])
            clock.at += timedelta(hours=15)
            seed = [(p.name, p.read_bytes()) for p in root.glob("*.json")]
            for side, text in enumerate(BRANCHES[status]):
                folder = root / str(side)
                folder.mkdir()
                for filename, data in seed:
                    (folder / filename).write_bytes(data)
                branch = build(folder, status == "relationship" and side == 0)
                rows.append(turn(branch, clock, text, False))
            if rows[0]["before"] != rows[1]["before"]:
                raise RuntimeError("Branch state mismatch")
        else:
            for index, (minute, text) in enumerate(scripts[0] if scripts else SCRIPT):
                clock.at = START + timedelta(minutes=minute)
                if index == 5:
                    engine = build(root)
                row = turn(engine, clock, text, int(repeat) != 3)
                row["restart"] = index == 5
                rows.append(row)
        return dict(name=name, turns=rows)


def run(folder, live=False, workers=1, holdout=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    names = [f"{s}-{i}" for s in STATES for i in range(1, 4)] + [s+"-pair" for s in BRANCHES]
    if holdout:
        raw = (ACCEPTANCE_DIR/"p1"/"holdout-v1.json").read_bytes()
        if hashlib.sha256(raw).hexdigest() != "2b20d7c0dfbb07f284123d1002abc9bdb1d470ca587809cf3cfdefd110816555":
            raise ValueError("Holdout file changed")
        scripts = json.loads(raw)
        names = [f"{s}-{i}" for i, s in enumerate(STATES, 1)]
    digest = hashlib.sha256()
    for p in sorted(BACKEND_DIR.glob("*.py")) + [Path(__file__)]:
        digest.update(p.read_bytes())
    meta = dict(version=git_commit(), live=live, fingerprint=digest.hexdigest(), names=names)
    (folder/"manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf8")
    jobs = [(name, live) for name in names]
    if holdout:
        jobs = [(name, live, [(minute, script[i]) for i, (minute, _) in enumerate(SCRIPT)])
                for name, script in zip(names, scripts)]
    with ExitStack() as stack:
        mapper = stack.enter_context(ProcessPoolExecutor(workers)).map if workers > 1 else map
        for result in mapper(trajectory, jobs):
            path = folder / (result["name"] + ".json")
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
            print(result["name"], len(result["turns"]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--holdout", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if not args.tag.replace("-", "").replace("_", "").isalnum():
        parser.error("Invalid tag")
    run(ACCEPTANCE_DIR/"p1"/args.tag, args.live, args.workers, args.holdout)
