"""
框架自检：用脚本化假引擎跑通“用例 → 指标 → 自动检查 → 报告 → 盲评”全链路。

不调用真实模型、不读写真实数据，用来验证验收框架本身是否可靠
（python -m acceptance.runner --self-check）。
"""

import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from . import runner
from .blind_eval import build_blind_sheet, render_blind_sheet, summarize_blind
from .cases_fixed import (
    CONTINUITY_CASES,
    FIXED_SINGLE_CASES,
    MEMORY_CASES,
    MULTITURN_SCRIPTS,
    SOAK_CASES,
)
from .cases_scene import SCENE_CASES
from .cases_warmth import WARMTH_CASES
from .models import AcceptanceCase


class _FakeRelationshipState:
    def __init__(self):
        self._status = "secret_crush"

    def set_status(self, user_id, status, reason="acceptance_setup"):
        self._status = status

    def get_status(self, user_id):
        return self._status


class _FakeMemoryManager:
    def __init__(self, data_dir):
        self._path = Path(data_dir) / "memory_facts.json"
        self._users = {}
        if self._path.exists():
            self._users = json.loads(self._path.read_text(encoding="utf-8"))

    def store_llm_facts(self, user_id, facts, raw=""):
        rows = self._users.setdefault(user_id, [])
        for item in facts:
            rows.append({"slot": item["slot"], "value": item["value"], "memory": f"{item['slot']}：{item['value']}"})
        self._path.write_text(json.dumps(self._users, ensure_ascii=False), encoding="utf-8")
        return {"status": "ok"}

    def get_all_memories(self, user_id):
        return list(self._users.get(user_id, []))


class ScriptedEngine:
    """假引擎：按输入返回固定脚本回复，用于验证框架而不是模型。"""

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.histories = {}
        self._turn_diag = {}
        self.relationship_state = _FakeRelationshipState()
        self.memory_manager = _FakeMemoryManager(data_dir)

    def chat_stream(self, user_id, message, should_stop=None):
        reply = "嗯，我在。"
        diag = {"retried": False, "fallback": False, "hard_violations": []}
        if message == "别想太多":
            reply = "别想太多啦，这很常见。"
        elif message == "确认关系":
            self.relationship_state.set_status(user_id, "dating")
            reply = "好呀。"
        elif message == "查记忆":
            memories = [item["memory"] for item in self.memory_manager.get_all_memories(user_id)]
            reply = "你在西安电子科技大学读书呀。" if any("西安电子科技大学" in m for m in memories) else "嗯，你说。"
        elif message == "坏回复":
            reply = "嗯。"
            diag = {"retried": True, "fallback": True, "hard_violations": ["fact_overreach"]}
        self._turn_diag[user_id] = diag
        yield reply

    def _reply_quality_violations(self, user_id, message, reply):
        return []


def _fake_factory(data_dir):
    return ScriptedEngine(data_dir)


def _check(checks, name, condition, detail=""):
    checks.append({"name": name, "ok": bool(condition), "detail": detail})


def run_self_check() -> dict:
    checks = []
    tmp_root = Path(tempfile.mkdtemp(prefix="xiaoxing-accept-selfcheck-"))
    try:
        # 1) 用例集完整性
        ids = [
            case.id for case in
            FIXED_SINGLE_CASES + MULTITURN_SCRIPTS + MEMORY_CASES + CONTINUITY_CASES
            + SCENE_CASES + WARMTH_CASES + SOAK_CASES
        ]
        _check(checks, "cases_count", len(FIXED_SINGLE_CASES) == 28, f"固定单轮={len(FIXED_SINGLE_CASES)}")
        _check(checks, "multiturn_count", len(MULTITURN_SCRIPTS) == 3 and all(3 <= len(c.turns) <= 5 for c in MULTITURN_SCRIPTS), f"多轮剧本={len(MULTITURN_SCRIPTS)}")
        _check(checks, "memory_case_count", len(MEMORY_CASES) == 6, f"记忆专项={len(MEMORY_CASES)}")
        _check(checks, "continuity_count", len(CONTINUITY_CASES) == 4, f"连续性={len(CONTINUITY_CASES)}")
        _check(checks, "scene_count", len(SCENE_CASES) == 22, f"口语场景={len(SCENE_CASES)}")
        _check(checks, "warmth_count", len(WARMTH_CASES) == 21, f"温度与退场={len(WARMTH_CASES)}")
        _check(checks, "soak_count", len(SOAK_CASES) == 1 and len(SOAK_CASES[0].turns) == 50, f"长对话={len(SOAK_CASES)}")
        _check(checks, "case_ids_unique", len(ids) == len(set(ids)), f"总数={len(ids)}")

        # 2) 自动检查：通过 / 失败 / 待人工
        pass_case = AcceptanceCase(
            id="self_pass", category="自检", title="通过用例", turns=("我在吗",),
            checks={"require_any": ["我在"]},
        )
        res = runner.run_case_once(pass_case, engine_factory=_fake_factory)
        _check(checks, "auto_pass", res["status"] == "pass", res["status"])

        fail_case = AcceptanceCase(
            id="self_fail", category="自检", title="失败用例", turns=("别想太多",),
            checks={"forbid": ["别想太多"]},
        )
        res = runner.run_case_once(fail_case, engine_factory=_fake_factory)
        forbid_check = next(c for c in res["checks"] if c["name"] == "forbid")
        _check(checks, "auto_fail", res["status"] == "fail" and "别想太多" in forbid_check["detail"], res["status"])

        manual_case = AcceptanceCase(id="self_manual", category="自检", title="人工用例", turns=("随便说点什么",))
        res = runner.run_case_once(manual_case, engine_factory=_fake_factory)
        _check(checks, "manual_status", res["status"] == "manual", res["status"])

        # 3) 关系状态检查
        rel_case = AcceptanceCase(
            id="self_rel", category="自检", title="关系用例", turns=("确认关系",),
            relationship_status="secret_crush", checks={"relationship_after": "dating"},
        )
        res = runner.run_case_once(rel_case, engine_factory=_fake_factory)
        _check(checks, "relationship_check", res["status"] == "pass" and res["relationship_after"] == "dating", res["relationship_after"])

        # 4) 模拟重启后记忆仍可读取
        mem_case = AcceptanceCase(
            id="self_mem", category="自检", title="记忆重启用例", turns=("查记忆",),
            setup={"memories": [{"slot": "school", "value": "西安电子科技大学"}], "new_engine": True},
            checks={"require_any": ["西安电子科技大学"]},
        )
        res = runner.run_case_once(mem_case, engine_factory=_fake_factory)
        _check(checks, "memory_restart", res["status"] == "pass", res["status"])

        # 5) 多轮剧本 + 重写/兜底诊断
        multi_case = AcceptanceCase(
            id="self_multi", category="自检", title="多轮用例", turns=("我在吗", "坏回复", "查记忆"),
        )
        res = runner.run_case_once(multi_case, engine_factory=_fake_factory)
        _check(
            checks, "multiturn_diag",
            len(res["turns"]) == 3 and res["turns"][1]["retried"] and res["turns"][1]["fallback"],
            json.dumps([(t["retried"], t["fallback"]) for t in res["turns"]]),
        )

        # 6) run 记录、报告与 JSON 落盘（指向临时目录，不污染真实 acceptance/）
        with mock.patch.object(runner, "RUNS_DIR", tmp_root / "runs"), \
                mock.patch.object(runner, "REPORTS_DIR", tmp_root / "reports"), \
                mock.patch.object(runner, "ensure_dirs", lambda: (
                    (tmp_root / "runs").mkdir(parents=True, exist_ok=True),
                    (tmp_root / "reports").mkdir(parents=True, exist_ok=True),
                )):
            record_old = runner.run_acceptance(
                suite="self", runs=1, tag="old",
                engine_factory=_fake_factory,
                cases=[pass_case, fail_case, rel_case],
            )
            record_new = runner.run_acceptance(
                suite="self", runs=1, tag="new",
                engine_factory=_fake_factory,
                cases=[pass_case, fail_case, rel_case],
            )
            report_text = Path(record_old["_paths"]["report"]).read_text(encoding="utf-8")
            json_ok = Path(record_old["_paths"]["json"]).exists()
            _check(checks, "report_sections",
                   all(key in report_text for key in ("小星验收报告", "自动失败清单", "逐条明细", "盲评与结论")),
                   "")
            _check(checks, "run_json_written", json_ok, str(record_old["_paths"]["json"]))
            _check(checks, "summary_counts",
                   record_old["summary"]["total_cases"] == 3 and record_old["summary"]["fail"] == 1,
                   json.dumps(record_old["summary"], ensure_ascii=False))

            # 7) 盲评：打乱可复现、隐藏版本、可汇总
            sheet_a = build_blind_sheet(record_old, record_new, seed=42)
            sheet_b = build_blind_sheet(record_old, record_new, seed=42)
            _check(checks, "blind_deterministic", sheet_a == sheet_b, f"items={len(sheet_a['items'])}")
            sheet_text = render_blind_sheet(sheet_a)
            _check(
                checks, "blind_sheet_rendered",
                "选项 A" in sheet_text and "选项 B" in sheet_text and "你更喜欢" in sheet_text,
                "",
            )
            _check(
                checks, "blind_key_complete",
                set(sheet_a["key"].keys()) == {"self_pass", "self_fail", "self_rel"},
                str(list(sheet_a["key"].keys())),
            )
            choices = {case_key: "A" for case_key in sheet_a["key"]}
            summary = summarize_blind(choices, sheet_a["key"])
            _check(
                checks, "blind_summary",
                summary["total"] == 3 and summary["new_wins"] + summary["old_wins"] == 3,
                json.dumps(summary),
            )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    return {"ok": all(item["ok"] for item in checks), "checks": checks}


def print_self_check(result: dict) -> bool:
    print("验收框架自检（不调用模型）：")
    for item in result["checks"]:
        mark = "OK " if item["ok"] else "FAIL"
        detail = f" :: {item['detail']}" if item["detail"] else ""
        print(f"  [{mark}] {item['name']}{detail}")
    print("结论：" + ("框架自检通过" if result["ok"] else "框架自检未通过"))
    return bool(result["ok"])


if __name__ == "__main__":
    raise SystemExit(0 if print_self_check(run_self_check()) else 1)
