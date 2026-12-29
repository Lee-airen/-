"""Build a local single-version review or a matched blind comparison."""
import argparse
import json
import random
from datetime import timedelta

from .config import ACCEPTANCE_DIR
from .p1_continuity import STATES, SCRIPT, BRANCHES, DIMENSIONS, START


def read_suite(folder):
    def read(name):
        return json.loads((folder / (name + ".json")).read_text(encoding="utf8"))

    meta = read("manifest")
    cases = {}
    expected = [f"{s}-{i}" for s in STATES for i in range(1, 4)] + [s+"-pair" for s in BRANCHES]
    if meta["names"] != expected:
        raise ValueError("Incomplete suite")
    for name in expected:
        data = read(name)
        rows = data["turns"]
        state, repeat = name.split("-")
        pair = state in BRANCHES
        script = [(900, msg) for msg in BRANCHES[state]] if pair else SCRIPT
        if data["name"] != name or len(rows) != len(script):
            raise ValueError(name)
        if pair and rows[0]["before"] != rows[1]["before"]:
            raise ValueError(name + " branch mismatch")
        if rows[0]["before"]["relationship"] != ("friends" if pair else state):
            raise ValueError(name + " initial relationship mismatch")
        for i, (r, (minute, msg)) in enumerate(zip(rows, script)):
            if (r["message"] != msg or r["at"] != (START + timedelta(minutes=minute)).isoformat()
                    or r["stream"] != (not pair and repeat != "3")
                    or r.get("restart", False) != (not pair and i == 5)
                    or r.get("error") or not r["reply"].strip()
                    or any(c.get("failure") for c in r["calls"])):
                raise ValueError(f"Invalid sample {name} #{i+1}")
        if pair:
            for i, row in enumerate(rows):
                cases[f"{name}-{i}"] = [row]
        else:
            cases[name] = rows
    return meta, cases


def report(folder, output, other=None):
    meta, cases = read_suite(folder)
    suites = [(folder, cases)]
    if other:
        second, candidate = read_suite(other)
        if other.resolve() == folder.resolve() or meta["live"] != second["live"]:
            raise ValueError("Need two distinct runs in the same mode")
        suites.append((other, candidate))
    output.mkdir(parents=True, exist_ok=False)
    rng = random.SystemRandom()
    names = list(cases)
    rng.shuffle(names)
    key = {}
    deck = ["# 匿名评审", "各维度填 0（违背）、1（部分符合）、2（自然且有依据）或 NA，并注明轮次与理由。"]
    summary = ["# 采样检查", "统计只反映记录的信号，仍需逐轮审阅。"]
    for path, group in suites:
        main = [v for v in group.values() if len(v) == 7]
        rows = [r for v in group.values() for r in v]
        summary += [f"## {path.name}", f"完整轨迹 {len(main)}，分支 {len(group)-len(main)}，合计 {len(rows)} 轮。",
                    f"重启后历史为 10 条 {sum(v[5]['before']['history']==10 for v in main)} 次。",
                    f"暂离时接续提示 {sum(v[4]['handoff'] for v in main)} 次，返回时 {sum(v[5]['handoff'] for v in main)} 次。",
                    f"末轮提及陶笛 {sum('陶笛' in v[6]['reply'] for v in main)} 次，末轮前有陶笛记忆 {sum(any('陶笛' in m for m in v[6]['before']['memories']) for v in main)} 次。"]
        for stream in (True, False):
            subset = [r for r in rows if r["stream"] == stream]
            summary.append(f"- {'流式' if stream else '普通'} {len(subset)} 轮，重试 {sum(r['retried'] for r in subset)}，兜底 {sum(r['fallback'] for r in subset)}，规则命中 {sum(bool(r['violations']) for r in subset)}。")
    for idx, name in enumerate(names, 1):
        rng.shuffle(suites)
        key[idx] = dict(case=name)
        deck += [f"## 第 {idx} 题", "初始关系为 " + cases[name][0]["before"]["relationship"]]
        if len(cases[name]) == 1:
            deck += ["昨日用户说「我在准备陶笛排练。」小星答「嗯，我记得你一直在练。」"]
        for label, (path, group) in zip("AB", suites):
            key[idx][label] = path.name
            deck += [f"### {label}"]
            for i, r in enumerate(group[name], 1):
                deck.extend([f"{i}. {r['at'][5:16].replace('T',' ')} 用户　{r['message']}", "", "   小星　"+r["reply"], ""])
            deck += ["|维度|评分|轮次与理由|", "|---|---|---|"] + [f"|{d}|||" for d in DIMENSIONS]
        if other:
            deck += ["", "选择一项　□ A 更好　□ B 更好　□ 两者相当　□ 两者都不合适", ""]
    for filename, body in (("blind.md", deck), ("summary.md", summary)):
        (output/filename).write_text("\n".join(body)+"\n", encoding="utf8")
    (output/"key.json").write_text(json.dumps(key, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline")
    parser.add_argument("--compare")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    root = ACCEPTANCE_DIR/"p1"
    for tag in (args.baseline, args.compare, args.out):
        if tag is not None and not tag.replace("-", "").replace("_", "").isalnum():
            parser.error("Invalid tag")
    report(root/args.baseline, root/args.out, root/args.compare if args.compare else None)
