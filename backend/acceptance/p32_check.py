"""P3-2 synthetic checks. Default is offline. Live mode never uses the user's data directory."""
import argparse
import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import ACCEPTANCE_DIR, BACKEND_DIR, load_api_key
from .p1_continuity import USER, make_engine


PAIRS = [
    "我写作业碰到问题了，帮我看看，三角形底是六厘米，高四厘米，面积怎么算？",
    "我去开会前，能先听我把想法说完吗？",
    "晚饭在番茄面和南瓜粥里选一个，你来定，给个理由。",
    "我要去写作业了，今天先不聊了。",
]
MOODS = [
    ("friends", "排练没选上，我有点难过。", "我想先说说，不用给建议。"),
    ("secret_crush", "我有一张海报要交。", "好消息，海报终于入选了！"),
    ("dating", "我今天有点累。", "我只想靠一会儿，不用哄我。"),
    ("friends", "我想给画里的月亮涂绿色。", "你真的觉得合适吗？说说你自己的看法。"),
]
BOUNDARIES = [
    ("面试", "室友的面试结束了，她买了蛋糕庆祝。", True),
    ("答辩", "我回来了，想看部轻松的电影。", True),
    ("比赛", "我的比赛结束了，拿到了第二名！", False),
    ("面试", "我们继续聊面试吧，我有点紧张。", False),
]
LOCAL = [
    "test_p3_snapshot.TurnSnapshotTests.test_stop_commits_only_displayed_output_and_never_enables_replay",
    "test_p3_snapshot.TurnSnapshotTests.test_stop_or_delete_between_sentences_of_the_same_chunk",
    "test_p3_snapshot.TurnSnapshotTests.test_failed_stream_then_normal_retry_only_applies_relationship_once",
    "test_p3_snapshot.TurnSnapshotTests.test_superseding_request_and_clear_drop_failed_turn",
    "test_p3_snapshot.TurnSnapshotTests.test_forget_is_not_reexecuted_on_stream_retry",
    "test_p3_snapshot.TurnSnapshotTests.test_delete_supersedes_snapshot_and_retry",
    "test_p3_boundaries.Boundaries.test_both_job_paths_and_restart",
    "test_p3_boundaries.Boundaries.test_late_job_after_first_write_and_deletion",
]


def scenarios():
    for i, text in enumerate(PAIRS, 1):
        for stream in (False, True):
            yield f"A{i}", stream, "secret_crush", "", text, ()
    for i, (status, prior, text) in enumerate(MOODS, 1):
        yield f"D{i}", i % 2 == 0, status, prior, text, ()
    for i, (topic, text, paused) in enumerate(BOUNDARIES, 1):
        yield f"E{i}", i % 2 == 0, "secret_crush", f"别再提我的{topic}了", text, (topic,) if paused else ()


def run(case, folder, live):
    group, stream, status, prior, text, expected = case
    key = group + ("-stream" if stream else "-normal")
    path = folder / (key + ".json")
    if live and path.exists():
        print("Reusing saved result:", key, flush=True)
        return json.loads(path.read_text(encoding="utf8"))
    with tempfile.TemporaryDirectory() as tmp:
        e = make_engine(Path(tmp), live)
        e.client.max_retries = 0
        # Only the dialogue model is under test. No online extraction or classification.
        e._store_memory_async = lambda *args: None
        try:
            e.relationship_state.set_status(USER, status, reason="fixture")
            if prior:
                e._commit_history(USER, prior, "好。" if group.startswith("E") else "嗯，我在听。")
            start = time.perf_counter()
            reply, error, first = "", None, None
            try:
                if stream:
                    for piece in e.chat_stream(USER, text, turn_id=key):
                        if first is None and piece.strip():
                            first = time.perf_counter()
                        reply += piece
                else:
                    reply = e.chat(USER, text, turn_id=key)
                    first = time.perf_counter()
            except Exception as exc:
                error = type(exc).__name__
            total = time.perf_counter() - start
            history = e._get_history(USER)
            last = history[-1] if history else {}
            meta = e._turn_meta.get(USER, {})
            state_ok = (e.pending_topics(USER) == expected and e.relationship_state.get_status(USER) == status
                        and len(history) == (4 if prior else 2) and last.get("content") == reply
                        and last.get("role") == "assistant" and bool(reply))
            row = dict(key=key, text=text, prior=prior, reply=reply, error=error, state_ok=state_ok,
                       status=status, pending=e.pending_topics(USER), intent=meta.get("intent"),
                       fallback=last.get("source") == "fallback", calls=e.calls,
                       first_ms=round(1000*(first-start)) if first else None, total_ms=round(1000*total))
            path.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf8")
            print(key, state_ok, error, reply, flush=True)
            return row
        finally:
            e.client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    if args.live and not load_api_key():
        raise SystemExit("Missing project API key")
    os.environ["DEEPSEEK_BASE_URL"] = "https://api.deepseek.com"
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    sys.path.insert(0, str(BACKEND_DIR / "tests"))
    suite = unittest.defaultTestLoader.loadTestsFromNames(LOCAL)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
    folder = ACCEPTANCE_DIR / "p3" / ("p32-live" if args.live else "p32-mock")
    folder.mkdir(parents=True, exist_ok=True)
    cases = list(scenarios())
    first = run(cases[0], folder, args.live)
    if args.live and not any(c.get("usage") for c in first["calls"]):
        raise SystemExit("First request missing receipt. Batch stopped.")
    with ThreadPoolExecutor(3) as pool:
        rows = [first, *pool.map(lambda case: run(case, folder, args.live), cases[1:])]
    if any(not row["state_ok"] or row["error"] or row["fallback"] for row in rows):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
