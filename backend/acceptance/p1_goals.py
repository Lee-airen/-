"""Independent synthetic goal probe. No developer history or known facts."""
import argparse
import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fact_extractor import memory_extraction_candidate
from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .config import ACCEPTANCE_DIR, git_commit

POSITIVE = (
    ("我计划长期练习书法。", "书法"),
    ("我的目标是成为一名景观设计师。", "景观设计师"),
    ("我打算坚持每天游泳。", "游泳"),
    ("我决心用两年学会法语。", "法语"),
    ("我准备长期研究古建筑。", "古建筑"),
    ("我以后想成为职业摄影师。", "摄影师"),
    ("我立志开一家自己的面包店。", "面包店"),
    ("我打算考取营养师资格证。", "营养师"),
    ("我计划每周练习两次攀岩。", "攀岩"),
    ("我的长期目标是完成一部长篇小说。", "小说"),
    ("我打算长期练习小提琴，明天要去参加演出。", "小提琴"),
    ("我决心成为一名舞蹈老师，下周三要去面试。", "舞蹈老师"),
)
NEGATIVE = (
    "我明天要参加书法比赛。", "我的同学计划成为景观设计师。", "我准备今晚去游泳。",
    "我明天想去听一节法语课。", "我打算周末参观古建筑。", "我下周有一场摄影考试。",
    "我计划明早去面包店。", "我在准备明天的营养师考试。", "如果我打算长期练习攀岩会怎么样？",
    "我打算今天读完一本小说。", "我明天要参加小提琴演出。", "我正在准备下周的舞蹈面试。",
)


def probe(folder, live):
    folder.mkdir(parents=True, exist_ok=False)
    cases = POSITIVE + tuple((s, "") for s in NEGATIVE)
    for index, (msg, target) in enumerate(cases):
        clock = Clock()
        with tempfile.TemporaryDirectory() as d, isolated_clock(clock), patch.dict(os.environ, {
            "XIAOXING_ENABLE_MEM0": "0", "DEEPSEEK_BASE_URL": "https://api.deepseek.com"
        }):
            engine = make_engine(Path(d), live)
            manager = engine.memory_manager
            try:
                gate = memory_extraction_candidate(msg)
                facts = engine._extract_memories_with_llm(USER, msg) if gate else []
                manager.store_facts(USER, [{"role": "user", "content": msg}])
                rules = manager.get_all_memories(USER)
                manager.store_llm_facts(USER, facts, raw=msg)
                written = manager.get_all_memories(USER)
                clock.at += timedelta(days=32)
                later = manager.get_all_memories(USER)
            finally:
                engine.client.close()

        def slots(rows, slot="goal"):
            return [r["value"] for r in rows if r["slot"] == slot]

        def correct(rows):
            values = slots(rows)
            return (len(values) == 1 and target in values[0] and
                    not any(t in values[0] for t in ("明天", "下周"))) if target else not values

        result = dict(version=git_commit(), live=live, message=msg, expected=target, gate=gate,
                      extracted=facts, rules=slots(rules), goals=slots(written),
                      events=slots(written, "recent_event"), after32=slots(later),
                      after32_events=slots(later, "recent_event"), calls=engine.calls,
                      extraction_ok=correct(facts), write_ok=correct(written), later_ok=correct(later))
        (folder/f"{index+1:02}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        print(index+1, gate, correct(facts), correct(written), correct(later), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    if not args.tag.replace("_", "").isalnum():
        parser.error("Invalid tag")
    probe(ACCEPTANCE_DIR/"p1"/args.tag, args.live)
