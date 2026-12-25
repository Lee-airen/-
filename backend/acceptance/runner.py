"""
验收运行器：在隔离的临时数据目录里逐条执行用例，记录指标与自动检查结果。

- 只走应用实际使用的 ChatEngine.chat_stream()（流式路径）；
- 每条用例独立临时目录，不读写真实 backend/data；
- 关闭 Mem0 与异步小模型记忆抽取，避免额外模型调用干扰；
- 不自动判断“像不像真人”：文风/情绪/关系只给指标与素材，交给人读与盲评。
"""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if __package__ in (None, ""):  # 允许直接运行本文件
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "acceptance"

from response_policy import _QUESTION_TAIL_RE  # noqa: E402

from .cases_fixed import (  # noqa: E402
    ALL_FIXED_CASES,
    CONTINUITY_CASES,
    FIXED_SINGLE_CASES,
    MEMORY_CASES,
    MULTITURN_SCRIPTS,
    SOAK_CASES,
)
from .cases_scene import SCENE_CASES  # noqa: E402
from .cases_warmth import WARMTH_CASES  # noqa: E402
from .checks import case_status, evaluate_checks  # noqa: E402
from .config import (  # noqa: E402
    DEFAULT_RUNS,
    MAX_TOKENS,
    MODEL_NAME,
    REPORTS_DIR,
    RUNS_DIR,
    SHUFFLE_SEED,
    TEMPERATURE,
    THRESHOLDS,
    ensure_dirs,
    git_commit,
    load_api_key,
    prompt_source_hash,
)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_USER_ID = "acceptance_user"

SUITES = {
    "fixed": FIXED_SINGLE_CASES,
    "multiturn": MULTITURN_SCRIPTS,
    "memory": MEMORY_CASES,
    "continuity": CONTINUITY_CASES,
    "scene": SCENE_CASES,
    "warmth": WARMTH_CASES,
    "soak": SOAK_CASES,
    "all": ALL_FIXED_CASES + SCENE_CASES,
}


def cases_for_suite(suite: str) -> list:
    if suite in ("real-dev", "real-holdout"):
        from .real_samples import load_real_cases
        return load_real_cases("dev" if suite == "real-dev" else "holdout")
    return list(SUITES.get(suite, FIXED_SINGLE_CASES))


def test_set_hash(cases) -> str:
    payload = json.dumps([case.to_dict() for case in cases], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


@contextlib.contextmanager
def frozen_hour(hour):
    """把“当前小时”固定到某天 hour:30（上海时间），用于深夜/时段类场景。"""
    if hour is None:
        yield None
        return
    from unittest import mock

    base = datetime.now(SHANGHAI_TZ).replace(
        hour=int(hour) % 24, minute=30, second=0, microsecond=0
    )

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return base.astimezone()
            return base.astimezone(tz)

    with mock.patch("chat_engine.datetime", _FrozenDateTime), mock.patch(
        "persona.datetime", _FrozenDateTime
    ):
        yield base


def default_engine_factory(data_dir: str):
    """真实引擎：与生产一致，仅关闭验收期间不需要的额外模型调用。"""
    os.environ.setdefault("XIAOXING_ENABLE_MEM0", "0")
    from chat_engine import ChatEngine

    engine = ChatEngine(api_key=load_api_key(), data_dir=data_dir)
    # 验收只测主对话路径；异步小模型记忆抽取会多打模型、引入噪声，这里置空。
    engine._fact_extractor_override = lambda message: []
    return engine


def _seed_relationship(engine, user_id: str, status: str):
    if status and status != "secret_crush":
        engine.relationship_state.set_status(user_id, status, reason="acceptance_setup")


def _seed_memories(engine, user_id: str, memories):
    if not memories or not getattr(engine, "memory_manager", None):
        return
    engine.memory_manager.store_llm_facts(user_id, list(memories))


def _seed_history(engine, user_id: str, history, base_ts: float):
    if not history:
        return
    rows = []
    for item in history:
        age_hours = float(item.get("age_hours", 0.0))
        rows.append({
            "role": item["role"],
            "content": item["content"],
            "ts": base_ts - age_hours * 3600.0,
        })
    rows.sort(key=lambda row: row["ts"])
    engine.histories[user_id] = rows


def _run_turn(engine, user_id: str, message: str) -> dict:
    start = time.perf_counter()
    first = None
    chunks = []
    error = None
    try:
        for token in engine.chat_stream(user_id, message):
            if first is None:
                first = time.perf_counter()
            if token:
                chunks.append(token)
    except Exception as exc:  # 记录错误而不是中断整轮验收
        error = f"{type(exc).__name__}: {exc}"
    end = time.perf_counter()

    reply = "".join(chunks).strip()
    diag = dict(getattr(engine, "_turn_diag", {}).get(user_id) or {})
    violations = []
    if not error and reply and hasattr(engine, "_reply_quality_violations"):
        try:
            violations = engine._reply_quality_violations(user_id, message, reply)
        except Exception:
            violations = []

    return {
        "message": message,
        "reply": reply,
        "error": error,
        "ttft_ms": round((first - start) * 1000, 1) if first is not None else None,
        "total_ms": round((end - start) * 1000, 1),
        "chars": len(reply),
        "question_tail": bool(_QUESTION_TAIL_RE.search(reply)) if reply else False,
        "violations": violations,
        "retried": bool(diag.get("retried")),
        "fallback": bool(diag.get("fallback")),
    }


def run_case_once(case, engine_factory=None, user_id: str = DEFAULT_USER_ID) -> dict:
    """在独立临时目录里跑完一条用例，返回结果字典（不含随机/时间元信息以外的全局状态）。"""
    factory = engine_factory or default_engine_factory
    tmp_dir = tempfile.mkdtemp(prefix="xiaoxing-accept-")
    try:
        with frozen_hour(case.setup.get("hour")) as frozen_base:
            base_ts = frozen_base.timestamp() if frozen_base is not None else time.time()
            engine = factory(tmp_dir)
            _seed_relationship(engine, user_id, case.relationship_status)
            _seed_memories(engine, user_id, case.setup.get("memories"))
            if case.setup.get("new_engine"):
                # 模拟重启：只保留已落盘的记忆与关系状态，短期历史为空
                engine = factory(tmp_dir)
            _seed_history(engine, user_id, case.setup.get("history"), base_ts)

            turns = []
            for message in case.turns:
                turns.append(_run_turn(engine, user_id, message))

            if case.setup.get("wait_summary"):
                thread = getattr(engine, "_summary_threads", {}).get(user_id)
                if thread is not None:
                    thread.join(timeout=30)

            relationship_after = engine.relationship_state.get_status(user_id)
            meta_after = (getattr(engine, "_turn_meta", {}) or {}).get(user_id) or {}
            cooldown_after = bool(meta_after.get("boundary_cooldown", False))
            summary_present = None
            if hasattr(engine, "_summary_store"):
                try:
                    summary_present = bool(engine._summary_store.get(user_id))
                except Exception:
                    summary_present = None
            memories_after = []
            if getattr(engine, "memory_manager", None):
                try:
                    memories_after = [
                        item.get("memory", "")
                        for item in engine.memory_manager.get_all_memories(user_id)
                    ]
                except Exception:
                    memories_after = []

        error = next((turn["error"] for turn in turns if turn["error"]), None)
        check_results = evaluate_checks(
            case,
            [turn["reply"] for turn in turns],
            relationship_status=relationship_after,
            memories=memories_after,
            error=error,
            cooldown_after=cooldown_after,
            summary_present=summary_present,
        )
        status = case_status(check_results, bool(case.checks))
        return {
            "case_id": case.id,
            "category": case.category,
            "title": case.title,
            "suite": case.suite,
            "relationship_status": case.relationship_status,
            "relationship_after": relationship_after,
            "cooldown_after": cooldown_after,
            "summary_present": summary_present,
            "checks_def": case.checks,
            "checks": check_results,
            "status": status,
            "notes": case.notes,
            "turns": turns,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def summarize(results: list) -> dict:
    counts = {"pass": 0, "fail": 0, "manual": 0}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1

    turns = [turn for item in results for turn in item["turns"]]
    ttfts = [turn["ttft_ms"] for turn in turns if turn.get("ttft_ms") is not None]
    totals = [turn["total_ms"] for turn in turns if turn.get("total_ms") is not None]
    chars = [turn["chars"] for turn in turns if turn.get("chars")]
    violation_counts = {}
    for turn in turns:
        for code in turn.get("violations", []):
            violation_counts[code] = violation_counts.get(code, 0) + 1

    def _avg(values):
        return round(sum(values) / len(values), 1) if values else None

    return {
        "total_cases": len(results),
        "pass": counts["pass"],
        "fail": counts["fail"],
        "manual": counts["manual"],
        "total_turns": len(turns),
        "error_turns": sum(1 for turn in turns if turn.get("error")),
        "ttft_ms_avg": _avg(ttfts),
        "ttft_ms_p50": _percentile(ttfts, 50),
        "ttft_ms_p95": _percentile(ttfts, 95),
        "total_ms_avg": _avg(totals),
        "avg_chars": _avg(chars),
        "question_tail_rate": round(
            sum(1 for turn in turns if turn.get("question_tail")) / len(turns), 3
        ) if turns else 0.0,
        "retried_turns": sum(1 for turn in turns if turn.get("retried")),
        "fallback_turns": sum(1 for turn in turns if turn.get("fallback")),
        "violation_counts": violation_counts,
    }


def run_acceptance(suite="fixed", runs=DEFAULT_RUNS, tag="", engine_factory=None, cases=None, progress=None) -> dict:
    """执行一个 suite，返回完整 run 记录并落盘 JSON + Markdown 报告。"""
    from .report import render_report

    selected = list(cases) if cases is not None else cases_for_suite(suite)
    runs = max(1, int(runs))
    results = []
    for case in selected:
        for run_index in range(1, runs + 1):
            result = run_case_once(case, engine_factory=engine_factory)
            result["run_index"] = run_index
            results.append(result)
            if progress:
                progress(result)

    run_id = time.strftime("%Y%m%d-%H%M%S") + (f"-{tag}" if tag else "")
    record = {
        "run_id": run_id,
        "date": datetime.now().astimezone().isoformat(timespec="seconds"),
        "suite": suite,
        "runs": runs,
        "git_commit": git_commit(),
        "model": MODEL_NAME,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "prompt_source_hash": prompt_source_hash(),
        "test_set_hash": test_set_hash(selected),
        "seed": SHUFFLE_SEED,
        "thresholds": THRESHOLDS,
        "summary": summarize(results),
        "results": results,
    }

    ensure_dirs()
    json_path = RUNS_DIR / f"{run_id}.json"
    json_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path = REPORTS_DIR / f"{run_id}.md"
    report_path.write_text(render_report(record), encoding="utf-8")
    record["_paths"] = {"json": str(json_path), "report": str(report_path)}
    return record


def _print_progress(result: dict):
    first_reply = result["turns"][0]["reply"] if result["turns"] else ""
    print(
        f"  [{result['status']:>6}] {result['case_id']:<24} {result['title']} :: "
        f"{first_reply[:28]!r}",
        flush=True,
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="小星验收运行器")
    parser.add_argument(
        "--suite",
        choices=list(SUITES.keys()) + ["real-dev", "real-holdout"],
        default="fixed",
    )
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--tag", default="")
    parser.add_argument("--case", default="", help="只跑指定 case id（调试用）")
    parser.add_argument("--dry-run", action="store_true", help="只列出用例，不调用模型")
    parser.add_argument("--self-check", action="store_true", help="用假引擎验证框架本身，不调用模型")
    args = parser.parse_args(argv)

    if args.self_check:
        from .self_check import print_self_check, run_self_check
        return 0 if print_self_check(run_self_check()) else 1

    try:
        cases = cases_for_suite(args.suite)
    except FileNotFoundError as exc:
        print(str(exc))
        return 2
    if args.case:
        cases = [case for case in cases if case.id == args.case]
    if args.dry_run:
        print(f"suite={args.suite} cases={len(cases)} test_set_hash={test_set_hash(cases)}")
        for case in cases:
            print(f"  {case.id:<24} [{case.category}] {case.title} ({len(case.turns)} 轮)")
        return 0

    if not cases:
        print("没有匹配的用例")
        return 2
    if not load_api_key():
        print("未找到 DEEPSEEK_API_KEY：请先在 backend/.env 配置")
        return 2

    print(f"开始验收：suite={args.suite} cases={len(cases)} runs={args.runs}", flush=True)
    record = run_acceptance(
        suite=args.suite, runs=args.runs, tag=args.tag,
        engine_factory=None, cases=cases, progress=_print_progress,
    )
    summary = record["summary"]
    print(
        f"完成：pass={summary['pass']} fail={summary['fail']} manual={summary['manual']} "
        f"error_turns={summary['error_turns']} avg_ttft={summary['ttft_ms_avg']}ms",
        flush=True,
    )
    print(f"JSON:   {record['_paths']['json']}")
    print(f"Report: {record['_paths']['report']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
