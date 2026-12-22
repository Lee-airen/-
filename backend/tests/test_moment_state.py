import sys
import unittest
from datetime import date, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from moment_state import MOMENT_STATES, select_moment_state  # noqa: E402
from persona import SHANGHAI_TZ, build_system_prompt, get_time_routine_state  # noqa: E402
from response_policy import (  # noqa: E402
    _DURATION_OVERREACH_RE,
    _SCHEDULE_OVERREACH_RE,
    _SELF_ACTION_RE,
)


class MomentStateTests(unittest.TestCase):
    def test_deterministic_within_same_day_and_period(self):
        day = date(2026, 12, 22)
        for period in MOMENT_STATES:
            with self.subTest(period=period):
                first = select_moment_state("u1", period, day)
                self.assertEqual(first, select_moment_state("u1", period, day))
                self.assertIn(first, MOMENT_STATES[period])
        # 未知时段回落到晚上，不会抛异常
        self.assertIn(select_moment_state("u1", "unknown", day), MOMENT_STATES["evening"])

    def test_all_moment_phrases_avoid_fact_overreach_triggers(self):
        for period, phrases in MOMENT_STATES.items():
            self.assertGreaterEqual(len(phrases), 3)
            for phrase in phrases:
                with self.subTest(period=period, phrase=phrase):
                    self.assertTrue(phrase.strip())
                    self.assertIsNone(_DURATION_OVERREACH_RE.search(phrase))
                    self.assertIsNone(_SCHEDULE_OVERREACH_RE.search(phrase))
                    self.assertIsNone(_SELF_ACTION_RE.search(phrase))

    def test_system_prompt_contains_today_and_moment_reference(self):
        now = datetime.now(SHANGHAI_TZ)
        period = get_time_routine_state(current_hour=now.hour, now=now)["period"]
        expected = select_moment_state("u1", period, now.date())
        prompt = build_system_prompt(
            user_id="u1", current_hour=now.hour, relationship_status="dating"
        )
        self.assertIn("今日生活参考（今天可直接当作已发生的自身生活素材）", prompt)
        self.assertIn("此刻参考（这会儿你大概在做什么，可选，像顺口一提，不必每轮都说）", prompt)
        self.assertIn(expected, prompt)


if __name__ == "__main__":
    unittest.main()
