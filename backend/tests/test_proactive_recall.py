import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from proactive_recall import (  # noqa: E402
    RECALL_CADENCE_TURNS,
    build_proactive_recall_hint,
    build_recall_hint,
    select_recall_fact,
)


def fact(memory, slot, recorded_at="2026-12-20T10:00:00+08:00"):
    return {
        "id": memory,
        "memory": memory,
        "slot": slot,
        "source": "fact",
        "recorded_at": recorded_at,
    }


class ProactiveRecallTests(unittest.TestCase):
    def test_skips_profile_slots(self):
        facts = [
            fact("名字：知夏", "name"),
            fact("现居地：西安", "location"),
            fact("老家：雄安", "hometown"),
            fact("年份：2026", "year"),
        ]
        self.assertIsNone(
            select_recall_fact(facts, "今天复习有点累", history=[], turn_count=RECALL_CADENCE_TURNS)
        )

    def test_skips_facts_already_retrieved_this_turn(self):
        facts = [fact("学校专业：西安电子科技大学", "school")]
        self.assertIsNone(
            select_recall_fact(
                facts,
                "今天复习有点累",
                history=[],
                other_memories=["学校专业：西安电子科技大学"],
                turn_count=RECALL_CADENCE_TURNS,
            )
        )

    def test_skips_facts_mentioned_in_recent_history(self):
        facts = [fact("约定：寒假一起去看电影", "agreement")]
        history = [
            {"role": "user", "content": "寒假一起去看电影吧"},
            {"role": "assistant", "content": "好呀，说好了。"},
        ]
        self.assertIsNone(
            select_recall_fact(
                facts, "今天复习有点累", history=history, turn_count=RECALL_CADENCE_TURNS
            )
        )

    def test_related_topic_triggers_even_off_cadence(self):
        facts = [fact("近期事件：下周要考专业课", "recent_event")]
        picked = select_recall_fact(
            facts, "我下周要考试了好紧张", history=[], turn_count=2
        )
        self.assertIsNotNone(picked)
        item, reason = picked
        self.assertEqual(reason, "related")
        self.assertEqual(item["slot"], "recent_event")

    def test_periodic_trigger_prefers_agreement_and_newest(self):
        facts = [
            fact("喜好：跑步", "hobby", "2026-12-21T10:00:00+08:00"),
            fact("约定：寒假一起去看电影", "agreement", "2026-12-19T10:00:00+08:00"),
            fact("约定：考完试一起吃饭", "agreement", "2026-12-21T10:00:00+08:00"),
        ]
        picked = select_recall_fact(
            facts, "今天复习有点累", history=[], turn_count=RECALL_CADENCE_TURNS
        )
        self.assertIsNotNone(picked)
        item, reason = picked
        self.assertEqual(reason, "periodic")
        # 约定优先于泛泛喜好；同为约定取更新的那条。
        self.assertEqual(item["memory"], "约定：考完试一起吃饭")

    def test_no_trigger_off_cadence_without_relevance(self):
        facts = [fact("约定：寒假一起去看电影", "agreement")]
        self.assertIsNone(
            select_recall_fact(
                facts, "今天复习有点累", history=[], turn_count=RECALL_CADENCE_TURNS - 1
            )
        )

    def test_boundary_cooldown_disables_recall(self):
        facts = [fact("约定：寒假一起去看电影", "agreement")]
        self.assertIsNone(
            select_recall_fact(
                facts,
                "寒假一起去看电影吧",
                history=[],
                turn_count=RECALL_CADENCE_TURNS,
                boundary_cooldown=True,
            )
        )

    def test_hint_wording_distinguishes_related_and_periodic(self):
        item = fact("约定：寒假一起去看电影", "agreement")
        related = build_recall_hint(item, "related")
        self.assertIn("寒假一起去看电影", related)
        self.assertIn("顺口带一句", related)
        periodic = build_recall_hint(item, "periodic")
        self.assertIn("接不上就放在心里", periodic)
        self.assertIn("别为了提而提", periodic)

    def test_build_hint_returns_none_when_nothing_to_recall(self):
        self.assertIsNone(
            build_proactive_recall_hint(
                [fact("名字：知夏", "name")], "今天复习有点累", turn_count=RECALL_CADENCE_TURNS
            )
        )


if __name__ == "__main__":
    unittest.main()
