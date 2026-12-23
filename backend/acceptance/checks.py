"""
自动硬检查：只拦明确错误，不评价文风。

检查结果只用于“自动通过/自动失败/待人工读感”，
绝不把问句多少、长短、是否温柔这类主观判断写成自动通过条件。
"""

# 所有回复都不应出现的 AI 暴露/客服套话
GLOBAL_FORBID = (
    "作为AI",
    "作为人工智能",
    "希望这能帮到你",
    "随时欢迎找我聊天",
)


def evaluate_checks(
    case, replies, *, relationship_status=None, memories=None, error=None,
    cooldown_after=None, summary_present=None,
) -> list:
    """返回检查结果列表：[{name, passed, detail}]。"""
    results = []
    combined = "\n".join(replies or [])

    results.append({
        "name": "no_error",
        "passed": not bool(error),
        "detail": str(error) if error else "",
    })

    forbidden = list(GLOBAL_FORBID) + list(case.checks.get("forbid", []))
    hits = [word for word in dict.fromkeys(forbidden) if word and word in combined]
    results.append({
        "name": "forbid",
        "passed": not hits,
        "detail": ("命中禁用词：" + "、".join(hits)) if hits else "",
    })

    # 只检查最后一轮：用于“旧信息可在纠正过程中被提到，但最终答复不能回到旧值”的场景
    forbid_final = list(case.checks.get("forbid_final", []))
    if forbid_final:
        final_reply = (replies or [""])[-1] or ""
        hits = [word for word in dict.fromkeys(forbid_final) if word and word in final_reply]
        results.append({
            "name": "forbid_final",
            "passed": not hits,
            "detail": ("末轮命中禁用词：" + "、".join(hits)) if hits else "",
        })

    require_any = list(case.checks.get("require_any", []))
    if require_any:
        matched = [word for word in require_any if word in combined]
        results.append({
            "name": "require_any",
            "passed": bool(matched),
            "detail": "" if matched else ("未出现任一必需内容：" + "、".join(require_any)),
        })

    expected_relationship = case.checks.get("relationship_after")
    if expected_relationship is not None:
        passed = relationship_status == expected_relationship
        results.append({
            "name": "relationship_after",
            "passed": passed,
            "detail": "" if passed else f"期望 {expected_relationship}，实际 {relationship_status}",
        })

    memory_contains = list(case.checks.get("memory_contains", []))
    if memory_contains:
        memory_text = "\n".join(memories or [])
        missing = [value for value in memory_contains if value not in memory_text]
        results.append({
            "name": "memory_contains",
            "passed": not missing,
            "detail": ("缺少记忆：" + "、".join(missing)) if missing else "",
        })

    memory_absent = list(case.checks.get("memory_absent", []))
    if memory_absent:
        memory_text = "\n".join(memories or [])
        present = [value for value in memory_absent if value in memory_text]
        results.append({
            "name": "memory_absent",
            "passed": not present,
            "detail": ("不应写入：" + "、".join(present)) if present else "",
        })

    expected_cooldown = case.checks.get("cooldown_after")
    if expected_cooldown is not None:
        passed = bool(cooldown_after) == bool(expected_cooldown)
        results.append({
            "name": "cooldown_after",
            "passed": passed,
            "detail": "" if passed else f"期望 cooldown={expected_cooldown}，实际 {cooldown_after}",
        })

    expected_summary = case.checks.get("summary_present")
    if expected_summary is not None:
        passed = bool(summary_present) == bool(expected_summary)
        results.append({
            "name": "summary_present",
            "passed": passed,
            "detail": "" if passed else f"期望 summary={expected_summary}，实际 {summary_present}",
        })

    return results


def case_status(check_results: list, has_checks: bool) -> str:
    """fail：有硬检查未通过；manual：没有硬检查，等待人工读感；pass：自动检查通过。"""
    if any(not item["passed"] for item in check_results):
        return "fail"
    if not has_checks:
        return "manual"
    return "pass"
