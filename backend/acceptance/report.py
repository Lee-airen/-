"""验收报告渲染：把 run 记录输出成便于人工阅读的 Markdown。"""

from .config import THRESHOLDS


def _fmt_ms(value) -> str:
    return "-" if value is None else f"{value} ms"


def render_report(record: dict) -> str:
    summary = record.get("summary", {})
    results = record.get("results", [])
    lines = []
    lines.append(f"# 小星验收报告 · {record.get('run_id', '')}")
    lines.append("")
    lines.append("> 本报告只做“防退化 + 诊断”：自动检查只拦明确错误，文风/情绪/关系是否自然由人工读感与盲评判断。")
    lines.append("")
    lines.append("## 一、基本信息")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("|---|---|")
    lines.append(f"| 项目版本（git commit） | `{record.get('git_commit', '')}` |")
    lines.append(f"| 测试日期 | {record.get('date', '')} |")
    lines.append(f"| Suite / Runs | `{record.get('suite', '')}` × {record.get('runs', 1)} |")
    lines.append(f"| 使用模型 | `{record.get('model', '')}`（temperature={record.get('temperature')}, max_tokens={record.get('max_tokens')}） |")
    lines.append(f"| 提示词源码指纹 | `{record.get('prompt_source_hash', '')}` |")
    lines.append(f"| 测试集版本 | `{record.get('test_set_hash', '')}` |")
    lines.append(f"| 盲评/顺序种子 | `{record.get('seed', '')}` |")
    lines.append("")
    lines.append("## 二、汇总")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---:|")
    lines.append(f"| 用例数 | {summary.get('total_cases', 0)} |")
    lines.append(f"| 自动通过（pass） | {summary.get('pass', 0)} |")
    lines.append(f"| 自动失败（fail） | {summary.get('fail', 0)} |")
    lines.append(f"| 待人工读感（manual） | {summary.get('manual', 0)} |")
    lines.append(f"| 出错轮次 | {summary.get('error_turns', 0)} |")
    lines.append(f"| 轮次总数 | {summary.get('total_turns', 0)} |")
    lines.append("")
    lines.append("### 诊断指标（只用于定位问题，不作为质量目标）")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---:|")
    lines.append(f"| TTFT 平均 / P50 / P95 | {_fmt_ms(summary.get('ttft_ms_avg'))} / {_fmt_ms(summary.get('ttft_ms_p50'))} / {_fmt_ms(summary.get('ttft_ms_p95'))} |")
    lines.append(f"| 单轮总耗时平均 | {_fmt_ms(summary.get('total_ms_avg'))} |")
    lines.append(f"| 平均回复字数 | {summary.get('avg_chars') if summary.get('avg_chars') is not None else '-'} |")
    lines.append(f"| 问句收尾率 | {summary.get('question_tail_rate', 0)} |")
    lines.append(f"| 触发重写轮次 | {summary.get('retried_turns', 0)} |")
    lines.append(f"| 落入兜底轮次 | {summary.get('fallback_turns', 0)} |")
    violations = summary.get("violation_counts") or {}
    if violations:
        detail = "、".join(f"{code}×{count}" for code, count in sorted(violations.items()))
        lines.append(f"| 自检违规码分布 | {detail} |")
    else:
        lines.append("| 自检违规码分布 | 无 |")
    lines.append("")

    # 分层结果
    by_category = {}
    for item in results:
        row = by_category.setdefault(item["category"], {"pass": 0, "fail": 0, "manual": 0, "total": 0})
        row["total"] += 1
        row[item["status"]] = row.get(item["status"], 0) + 1
    lines.append("## 三、分层结果")
    lines.append("")
    lines.append("| 类别 | 用例数 | pass | fail | manual |")
    lines.append("|---|---:|---:|---:|---:|")
    for category, row in by_category.items():
        lines.append(f"| {category} | {row['total']} | {row['pass']} | {row['fail']} | {row['manual']} |")
    lines.append("")

    # 自动失败清单
    failures = [item for item in results if item["status"] == "fail"]
    lines.append("## 四、自动失败清单")
    lines.append("")
    if not failures:
        lines.append("无自动检查失败用例。")
    else:
        for item in failures:
            failed_checks = [check for check in item["checks"] if not check["passed"]]
            detail = "；".join(f"{check['name']}: {check['detail'] or '未通过'}" for check in failed_checks)
            lines.append(f"- **{item['case_id']}**（{item['title']}，run {item.get('run_index', 1)}）：{detail}")
    lines.append("")

    # 逐条明细
    lines.append("## 五、逐条明细")
    lines.append("")
    for item in results:
        lines.append(f"### {item['case_id']} · {item['title']}")
        lines.append("")
        lines.append(
            f"- 类别：{item['category']} ｜ 关系：{item['relationship_status']} → {item['relationship_after']} "
            f"｜ 状态：**{item['status']}** ｜ run {item.get('run_index', 1)}"
        )
        if item.get("notes"):
            lines.append(f"- 人工观察提示：{item['notes']}")
        for index, turn in enumerate(item["turns"], 1):
            prefix = f"第 {index} 轮" if len(item["turns"]) > 1 else "输入"
            lines.append("")
            lines.append(f"- {prefix}（知夏）：{turn['message']}")
            reply = turn["reply"] or "（空）"
            lines.append(f"- 小星：{reply}")
            flags = []
            if turn.get("retried"):
                flags.append("触发重写")
            if turn.get("fallback"):
                flags.append("落入兜底")
            if turn.get("violations"):
                flags.append("违规码=" + ",".join(turn["violations"]))
            flag_text = "；".join(flags) if flags else "无"
            lines.append(
                f"  - 指标：TTFT {_fmt_ms(turn.get('ttft_ms'))} ｜ 总耗时 {_fmt_ms(turn.get('total_ms'))} ｜ "
                f"{turn.get('chars', 0)} 字 ｜ 问句收尾={'是' if turn.get('question_tail') else '否'} ｜ {flag_text}"
            )
            if turn.get("error"):
                lines.append(f"  - 错误：{turn['error']}")
        check_text = "；".join(
            f"{check['name']}={'通过' if check['passed'] else '未通过'}"
            + (f"（{check['detail']}）" if check["detail"] else "")
            for check in item["checks"]
        )
        lines.append(f"- 自动检查：{check_text}")
        if item["status"] != "fail":
            lines.append("- 人工读感（待评，1–5）：人格一致 __ ｜ 对话自然度 __ ｜ 情绪连续 __ ｜ 关系合理 __ ｜ 理由：____")
        lines.append("")
    lines.append("")

    # 门槛与结论
    hard = THRESHOLDS.get("hard", {})
    lines.append("## 六、验收门槛（初版，基线后可校准）")
    lines.append("")
    lines.append("**硬性要求（出现即不通过）**：")
    lines.append("")
    for key, value in hard.items():
        lines.append(f"- {key} = {value}")
    lines.append(f"- 人工维度均值 ≥ {THRESHOLDS.get('manual_min_avg')}（{' / '.join(THRESHOLDS.get('manual_dimensions', ()))}）")
    lines.append("")
    lines.append("## 七、盲评与结论（待填写）")
    lines.append("")
    lines.append("- 盲评：用 `python -m acceptance.blind_eval --old <旧run.json> --new <新run.json>` 生成 A/B 表，由评价者盲选并写理由。")
    lines.append("- 失败模式归类（记忆丢失/记忆错误/记忆污染/人格漂移/情绪断层/上下文遗忘/关系错位/机械化表达/过度迎合/过度主动/事实越界/机械兜底/关系误判）：____")
    lines.append("- 结论：通过 / 附条件通过 / 不通过：____")
    lines.append("- 版本评价（实际改善、退化、遗留问题）：____")
    lines.append("")
    return "\n".join(lines)
