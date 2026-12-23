"""
盲评对比工具：把旧/新两个版本的回复打乱成 A/B 选项，隐藏版本标识。

用法：
  python -m acceptance.blind_eval --old acceptance/runs/<old>.json \
      --new acceptance/runs/<new>.json --out acceptance/reports/blind_<tag>.md

输出：
  - 盲评表 Markdown（给评价者看，不含版本信息）
  - 同名 .key.json（映射关系，评价完成前不要打开）
"""

import argparse
import json
import random
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "acceptance"

from .config import SHUFFLE_SEED, ensure_dirs  # noqa: E402


def _index_results(record: dict) -> dict:
    indexed = {}
    for item in record.get("results", []):
        key = item["case_id"]
        if item.get("run_index", 1) != 1:
            key = f"{item['case_id']}#{item.get('run_index')}"
        indexed.setdefault(key, item)
    return indexed


def build_blind_sheet(old_record: dict, new_record: dict, seed: int = SHUFFLE_SEED) -> dict:
    old_index = _index_results(old_record)
    new_index = _index_results(new_record)
    rng = random.Random(seed)
    items = []
    key_map = {}
    for case_key, old_item in old_index.items():
        new_item = new_index.get(case_key)
        if not new_item:
            continue
        swap = rng.random() < 0.5
        old_reply = "\n".join(turn["reply"] for turn in old_item["turns"])
        new_reply = "\n".join(turn["reply"] for turn in new_item["turns"])
        option_a, option_b = (new_reply, old_reply) if swap else (old_reply, new_reply)
        key_map[case_key] = {"A": "new" if swap else "old", "B": "old" if swap else "new"}
        items.append({
            "case_id": case_key,
            "title": old_item.get("title", ""),
            "category": old_item.get("category", ""),
            "turns": [turn["message"] for turn in old_item["turns"]],
            "option_a": option_a,
            "option_b": option_b,
        })
    return {"items": items, "key": key_map, "seed": seed}


def render_blind_sheet(sheet: dict, old_label: str = "旧版本", new_label: str = "新版本") -> str:
    lines = []
    lines.append("# 小星盲评表（A/B）")
    lines.append("")
    lines.append(
        f"> 说明：以下每条给出两个版本的回复（A / B），顺序已随机打乱，你不需要知道哪个是{old_label}、哪个是{new_label}。"
        "请只凭“像不像小星发的微信”判断：先选更喜欢的一个（A / B / 差不多），再给 4 个维度打 1–5 分并写一句理由。"
    )
    lines.append("> 评分：1 明显不符合 / 2 有较明显问题 / 3 基本符合 / 4 良好 / 5 优秀。")
    lines.append("")
    for index, item in enumerate(sheet["items"], 1):
        lines.append(f"## {index}. {item['case_id']} · {item['title']}")
        lines.append("")
        lines.append(f"- 类别：{item['category']}")
        for turn_index, message in enumerate(item["turns"], 1):
            prefix = f"第 {turn_index} 轮" if len(item["turns"]) > 1 else "输入"
            lines.append(f"- {prefix}：{message}")
        lines.append("")
        lines.append("**选项 A**")
        lines.append("")
        lines.append("> " + item["option_a"].replace("\n", "\n> "))
        lines.append("")
        lines.append("**选项 B**")
        lines.append("")
        lines.append("> " + item["option_b"].replace("\n", "\n> "))
        lines.append("")
        lines.append("| 你更喜欢 | 人格一致 | 对话自然度 | 情绪连续 | 关系合理 | 理由 |")
        lines.append("|---|---:|---:|---:|---:|---|")
        lines.append("| A / B / 差不多 |  |  |  |  |  |")
        lines.append("")
    return "\n".join(lines)


def summarize_blind(choices: dict, key_map: dict) -> dict:
    """choices: {case_id: 'A' | 'B' | 'tie'} → 统计新版本胜/负/平。"""
    summary = {"total": 0, "new_wins": 0, "old_wins": 0, "ties": 0}
    for case_key, choice in (choices or {}).items():
        mapping = key_map.get(case_key)
        if not mapping:
            continue
        summary["total"] += 1
        picked = str(choice or "").strip().upper()
        if picked not in ("A", "B"):
            summary["ties"] += 1
            continue
        if mapping.get(picked) == "new":
            summary["new_wins"] += 1
        else:
            summary["old_wins"] += 1
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成 A/B 盲评表")
    parser.add_argument("--old", required=True, help="旧版本 run JSON")
    parser.add_argument("--new", required=True, help="新版本 run JSON")
    parser.add_argument("--out", required=True, help="盲评表 Markdown 输出路径")
    parser.add_argument("--seed", type=int, default=SHUFFLE_SEED)
    args = parser.parse_args(argv)

    old_record = json.loads(Path(args.old).read_text(encoding="utf-8"))
    new_record = json.loads(Path(args.new).read_text(encoding="utf-8"))
    sheet = build_blind_sheet(old_record, new_record, seed=args.seed)

    ensure_dirs()
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_blind_sheet(sheet), encoding="utf-8")
    key_path = out_path.with_suffix(out_path.suffix + ".key.json")
    key_path.write_text(
        json.dumps({"seed": sheet["seed"], "key": sheet["key"]}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"盲评表：{out_path}（共 {len(sheet['items'])} 条）")
    print(f"映射密钥：{key_path}（评价完成前不要打开）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
