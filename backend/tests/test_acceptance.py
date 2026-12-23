import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from acceptance import runner  # noqa: E402
from acceptance.blind_eval import (  # noqa: E402
    build_blind_sheet,
    render_blind_sheet,
    summarize_blind,
)
from acceptance.cases_fixed import (  # noqa: E402
    ALL_FIXED_CASES,
    CONTINUITY_CASES,
    FIXED_SINGLE_CASES,
    MEMORY_CASES,
    MULTITURN_SCRIPTS,
    SOAK_CASES,
)
from acceptance.cases_scene import SCENE_CASES  # noqa: E402
from acceptance.checks import case_status, evaluate_checks  # noqa: E402
from acceptance.config import prompt_source_hash  # noqa: E402
from acceptance.models import AcceptanceCase  # noqa: E402
from acceptance.self_check import ScriptedEngine, run_self_check  # noqa: E402


def fake_factory(data_dir):
    return ScriptedEngine(data_dir)


class AcceptanceCaseSetTests(unittest.TestCase):
    def test_case_counts_and_unique_ids(self):
        self.assertEqual(len(FIXED_SINGLE_CASES), 28)
        self.assertEqual(len(MULTITURN_SCRIPTS), 3)
        self.assertEqual(len(MEMORY_CASES), 6)
        self.assertEqual(len(CONTINUITY_CASES), 4)
        self.assertEqual(len(SCENE_CASES), 22)
        self.assertEqual(len(SOAK_CASES), 1)
        self.assertEqual(len(SOAK_CASES[0].turns), 50)
        all_cases = ALL_FIXED_CASES + SCENE_CASES + SOAK_CASES
        ids = [case.id for case in all_cases]
        self.assertEqual(len(ids), len(set(ids)))

    def test_case_fields_are_well_formed(self):
        for case in ALL_FIXED_CASES + SCENE_CASES:
            with self.subTest(case=case.id):
                self.assertTrue(case.id)
                self.assertTrue(case.category)
                self.assertTrue(case.title)
                self.assertGreaterEqual(len(case.turns), 1)
                self.assertTrue(all(isinstance(turn, str) and turn.strip() for turn in case.turns))
                self.assertIn(case.relationship_status, ("secret_crush", "dating", "friends"))
                self.assertIsInstance(case.checks, dict)
                self.assertIsInstance(case.setup, dict)

    def test_multiturn_scripts_have_three_to_five_turns(self):
        for case in MULTITURN_SCRIPTS:
            with self.subTest(case=case.id):
                self.assertTrue(3 <= len(case.turns) <= 5)

    def test_fixed_cases_cover_all_required_categories(self):
        categories = {case.category for case in FIXED_SINGLE_CASES}
        self.assertEqual(
            categories,
            {"基础对话", "人格一致", "情绪表达", "记忆调用", "上下文理解", "关系认知", "认知边界", "异常处理"},
        )

    def test_prompt_source_hash_is_stable_hex(self):
        first = prompt_source_hash()
        self.assertEqual(len(first), 12)
        self.assertEqual(first, prompt_source_hash())


class CheckEvaluationTests(unittest.TestCase):
    def test_global_forbid_and_case_forbid(self):
        case = AcceptanceCase(id="c", category="t", title="t", turns=("hi",), checks={"forbid": ["别想太多"]})
        results = evaluate_checks(case, ["作为AI，别想太多啦"], error=None)
        forbid = next(item for item in results if item["name"] == "forbid")
        self.assertFalse(forbid["passed"])
        self.assertIn("作为AI", forbid["detail"])
        self.assertIn("别想太多", forbid["detail"])
        self.assertEqual(case_status(results, has_checks=True), "fail")

    def test_require_any_relationship_and_memory_checks(self):
        case = AcceptanceCase(
            id="c", category="t", title="t", turns=("hi",),
            checks={
                "require_any": ["西安", "西电"],
                "relationship_after": "dating",
                "memory_contains": ["跑步"],
                "memory_absent": ["香菜"],
            },
        )
        ok = evaluate_checks(
            case, ["你在西安读书"], relationship_status="dating",
            memories=["喜好：跑步"], error=None,
        )
        self.assertTrue(all(item["passed"] for item in ok))
        self.assertEqual(case_status(ok, has_checks=True), "pass")

        bad = evaluate_checks(
            case, ["嗯"], relationship_status="friends",
            memories=["喜好：跑步", "不喜欢：香菜"], error=None,
        )
        failed = {item["name"] for item in bad if not item["passed"]}
        self.assertEqual(failed, {"require_any", "relationship_after", "memory_absent"})

    def test_forbid_final_only_checks_last_turn(self):
        case = AcceptanceCase(
            id="c", category="t", title="t", turns=("a", "b"),
            checks={"forbid_final": ["西安"]},
        )
        # 首轮纠正旧信息时可以提旧值，末轮不能回到旧值
        ok = evaluate_checks(case, ["之前是西安，现在记下成都了。", "成都。"], error=None)
        self.assertTrue(all(item["passed"] for item in ok))
        bad = evaluate_checks(case, ["成都。", "应该是西安吧。"], error=None)
        forbid_final = next(item for item in bad if item["name"] == "forbid_final")
        self.assertFalse(forbid_final["passed"])
        self.assertIn("西安", forbid_final["detail"])

    def test_case_without_checks_is_manual(self):
        case = AcceptanceCase(id="c", category="t", title="t", turns=("hi",))
        results = evaluate_checks(case, ["嗯，我在。"], error=None)
        self.assertEqual(case_status(results, has_checks=False), "manual")


class RunnerTests(unittest.TestCase):
    def test_run_case_once_pass_fail_manual(self):
        pass_case = AcceptanceCase(
            id="p", category="自检", title="p", turns=("我在吗",), checks={"require_any": ["我在"]}
        )
        fail_case = AcceptanceCase(
            id="f", category="自检", title="f", turns=("别想太多",), checks={"forbid": ["别想太多"]}
        )
        manual_case = AcceptanceCase(id="m", category="自检", title="m", turns=("随便",))
        self.assertEqual(runner.run_case_once(pass_case, engine_factory=fake_factory)["status"], "pass")
        self.assertEqual(runner.run_case_once(fail_case, engine_factory=fake_factory)["status"], "fail")
        self.assertEqual(runner.run_case_once(manual_case, engine_factory=fake_factory)["status"], "manual")

    def test_run_case_once_records_metrics_and_diagnostics(self):
        case = AcceptanceCase(id="m", category="自检", title="m", turns=("我在吗", "坏回复"))
        result = runner.run_case_once(case, engine_factory=fake_factory)
        self.assertEqual(len(result["turns"]), 2)
        first, second = result["turns"]
        self.assertIsNotNone(first["ttft_ms"])
        self.assertGreaterEqual(first["total_ms"], 0)
        self.assertEqual(first["chars"], len("嗯，我在。"))
        self.assertFalse(first["retried"])
        self.assertTrue(second["retried"])
        self.assertTrue(second["fallback"])
        self.assertEqual(result["checks"][0]["name"], "no_error")

    def test_run_case_once_memory_restart_and_relationship(self):
        mem_case = AcceptanceCase(
            id="mem", category="自检", title="mem", turns=("查记忆",),
            setup={"memories": [{"slot": "school", "value": "西安电子科技大学"}], "new_engine": True},
            checks={"require_any": ["西安电子科技大学"]},
        )
        self.assertEqual(runner.run_case_once(mem_case, engine_factory=fake_factory)["status"], "pass")

        rel_case = AcceptanceCase(
            id="rel", category="自检", title="rel", turns=("确认关系",),
            relationship_status="secret_crush", checks={"relationship_after": "dating"},
        )
        result = runner.run_case_once(rel_case, engine_factory=fake_factory)
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["relationship_after"], "dating")

    def test_frozen_hour_patches_prompt_clock(self):
        from persona import SHANGHAI_TZ, get_time_routine_state
        import persona

        with runner.frozen_hour(23):
            now = persona.datetime.now(SHANGHAI_TZ)
            self.assertEqual(now.hour, 23)
            self.assertEqual(get_time_routine_state(now=now)["period"], "evening")

    def test_run_acceptance_writes_json_and_report(self):
        tmp_root = Path(tempfile.mkdtemp(prefix="xiaoxing-accept-test-"))
        self.addCleanup(shutil.rmtree, tmp_root, True)
        cases = [
            AcceptanceCase(id="p", category="自检", title="p", turns=("我在吗",), checks={"require_any": ["我在"]}),
            AcceptanceCase(id="f", category="自检", title="f", turns=("别想太多",), checks={"forbid": ["别想太多"]}),
        ]
        with mock.patch.object(runner, "RUNS_DIR", tmp_root / "runs"), \
                mock.patch.object(runner, "REPORTS_DIR", tmp_root / "reports"), \
                mock.patch.object(runner, "ensure_dirs", lambda: (
                    (tmp_root / "runs").mkdir(parents=True, exist_ok=True),
                    (tmp_root / "reports").mkdir(parents=True, exist_ok=True),
                )):
            record = runner.run_acceptance(suite="self", runs=1, tag="t", engine_factory=fake_factory, cases=cases)

        self.assertEqual(record["summary"]["total_cases"], 2)
        self.assertEqual(record["summary"]["pass"], 1)
        self.assertEqual(record["summary"]["fail"], 1)
        json_path = Path(record["_paths"]["json"])
        report_path = Path(record["_paths"]["report"])
        self.assertTrue(json_path.exists())
        self.assertTrue(report_path.exists())
        saved = json.loads(json_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["prompt_source_hash"], prompt_source_hash())
        self.assertEqual(saved["model"], "deepseek-flash")
        report = report_path.read_text(encoding="utf-8")
        for section in ("小星验收报告", "自动失败清单", "逐条明细", "盲评与结论"):
            self.assertIn(section, report)

    def test_summarize_aggregates_metrics(self):
        results = [
            {
                "status": "pass",
                "turns": [
                    {"ttft_ms": 100.0, "total_ms": 300.0, "chars": 10, "question_tail": False,
                     "violations": [], "retried": False, "fallback": False, "error": None},
                    {"ttft_ms": 200.0, "total_ms": 500.0, "chars": 20, "question_tail": True,
                     "violations": ["fact_overreach"], "retried": True, "fallback": False, "error": None},
                ],
            },
            {
                "status": "fail",
                "turns": [
                    {"ttft_ms": None, "total_ms": 100.0, "chars": 0, "question_tail": False,
                     "violations": [], "retried": False, "fallback": False, "error": "boom"},
                ],
            },
        ]
        summary = runner.summarize(results)
        self.assertEqual(summary["total_cases"], 2)
        self.assertEqual(summary["total_turns"], 3)
        self.assertEqual(summary["error_turns"], 1)
        self.assertEqual(summary["ttft_ms_avg"], 150.0)
        self.assertEqual(summary["question_tail_rate"], round(1 / 3, 3))
        self.assertEqual(summary["retried_turns"], 1)
        self.assertEqual(summary["violation_counts"], {"fact_overreach": 1})


class BlindEvalTests(unittest.TestCase):
    def _record(self, replies):
        return {
            "results": [
                {
                    "case_id": "c1", "run_index": 1, "title": "t", "category": "cat",
                    "turns": [{"message": "hi", "reply": reply}],
                }
                for reply in replies
            ]
        }

    def test_blind_sheet_hides_versions_and_is_deterministic(self):
        old = self._record(["旧回复"])
        new = self._record(["新回复"])
        sheet_a = build_blind_sheet(old, new, seed=7)
        sheet_b = build_blind_sheet(old, new, seed=7)
        self.assertEqual(sheet_a, sheet_b)
        item = sheet_a["items"][0]
        self.assertEqual({item["option_a"], item["option_b"]}, {"旧回复", "新回复"})
        mapping = sheet_a["key"]["c1"]
        self.assertEqual({mapping["A"], mapping["B"]}, {"old", "new"})
        text = render_blind_sheet(sheet_a)
        self.assertIn("选项 A", text)
        self.assertIn("选项 B", text)
        self.assertNotIn("旧版本", text.split("## 1.")[1].split("\n")[0])
        self.assertIn("你更喜欢", text)

    def test_summarize_blind_counts_wins_and_ties(self):
        key = {"c1": {"A": "new", "B": "old"}, "c2": {"A": "old", "B": "new"}, "c3": {"A": "new", "B": "old"}}
        summary = summarize_blind({"c1": "A", "c2": "A", "c3": "差不多"}, key)
        self.assertEqual(summary, {"total": 3, "new_wins": 1, "old_wins": 1, "ties": 1})


class SelfCheckTests(unittest.TestCase):
    def test_self_check_passes(self):
        result = run_self_check()
        failed = [item for item in result["checks"] if not item["ok"]]
        self.assertTrue(result["ok"], f"自检失败项: {failed}")


class TurnDiagTests(unittest.TestCase):
    def test_chat_stream_records_retry_and_fallback_diag(self):
        from chat_engine import ChatEngine
        from response_policy import DATING_GREETING_FALLBACKS

        tmp_dir = tempfile.mkdtemp(prefix="xiaoxing-diag-test-")
        self.addCleanup(shutil.rmtree, tmp_dir, True)
        engine = ChatEngine(
            api_key="test-key",
            data_dir=tmp_dir,
            relationship_classifier=lambda current, _msg: {
                "next_status": current, "confidence": "low", "reason": "test",
            },
        )
        engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")

        cold = "晚上好呀。今天过得怎么样？"
        cold_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=cold))]
        )
        chunks = [SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content=cold))]
        )]
        with mock.patch.object(
            engine.client.chat.completions,
            "create",
            side_effect=[iter(chunks), cold_response, cold_response],
        ), mock.patch.object(engine, "_store_memory_async"):
            text = "".join(engine.chat_stream("u1", "小星姐，晚上好啊"))

        diag = engine._turn_diag["u1"]
        self.assertTrue(diag["retried"])
        self.assertTrue(diag["fallback"])
        self.assertIn("dating_greeting_cold", diag["hard_violations"])
        self.assertIn(text, DATING_GREETING_FALLBACKS)


if __name__ == "__main__":
    unittest.main()
