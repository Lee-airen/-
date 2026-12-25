import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from session_handoff import (  # noqa: E402
    HANDOFF_GAP_SECONDS,
    HANDOFF_MAX_AGE_SECONDS,
    build_session_handoff_hint,
)

# 固定时间戳：2027-01-15 16:00（上海时间），避免依赖真实时钟
NOW = 1_800_000_000.0


def msg(role, content, ts):
    return {"role": role, "content": content, "ts": ts}


class SessionHandoffTests(unittest.TestCase):
    def _history(self, gap, last_user="我明天要去参加活动", last_reply="活动怎么样，还顺利吗？"):
        ts = NOW - gap
        return [
            msg("user", "小星姐，晚上好", ts - 120),
            msg("assistant", "知夏，晚上好呀。", ts - 119),
            msg("user", last_user, ts - 10),
            msg("assistant", last_reply, ts),
        ]

    def test_returns_none_for_recent_conversation(self):
        history = self._history(gap=HANDOFF_GAP_SECONDS - 60)
        self.assertIsNone(build_session_handoff_hint(history, NOW, user_message="小星姐，晚上好"))

    def test_returns_none_when_too_old(self):
        history = self._history(gap=HANDOFF_MAX_AGE_SECONDS + 60)
        self.assertIsNone(build_session_handoff_hint(history, NOW, user_message="小星姐，晚上好"))

    def test_returns_none_without_history_or_during_cooldown(self):
        self.assertIsNone(build_session_handoff_hint([], NOW, user_message="小星姐，晚上好"))
        history = self._history(gap=3 * 3600)
        self.assertIsNone(
            build_session_handoff_hint(
                history, NOW, user_message="小星姐，晚上好", boundary_cooldown=True
            )
        )

    def test_skips_low_energy_or_farewell_current_message(self):
        history = self._history(gap=3 * 3600)
        self.assertIsNone(build_session_handoff_hint(history, NOW, user_message="嗯嗯"))
        self.assertIsNone(build_session_handoff_hint(history, NOW, user_message="晚安"))

    def test_new_session_hint_quotes_last_substantive_exchange(self):
        history = self._history(gap=3 * 3600)
        hint = build_session_handoff_hint(history, NOW, user_message="小星姐，晚上好呀")
        self.assertIsNotNone(hint)
        self.assertIn("上次（今天早些时候）你们聊到", hint)
        self.assertIn("我明天要去参加活动", hint)
        self.assertIn("活动怎么样，还顺利吗？", hint)
        self.assertIn("别像在复述聊天记录", hint)

    def test_yesterday_label_and_skips_trailing_farewell(self):
        ts = NOW - 26 * 3600
        history = [
            msg("user", "我明天要去参加活动", ts - 40),
            msg("assistant", "活动怎么样，还顺利吗？", ts - 30),
            msg("user", "晚安", ts - 10),
            msg("assistant", "晚安。被子盖好。", ts),
        ]
        hint = build_session_handoff_hint(history, NOW, user_message="小星姐，中午好啊")
        self.assertIsNotNone(hint)
        self.assertIn("上次（昨天）你们聊到", hint)
        self.assertIn("我明天要去参加活动", hint)
        self.assertNotIn("晚安", hint)

    def test_long_excerpt_is_truncated(self):
        long_text = "我" + "真的" * 40
        history = self._history(gap=3 * 3600, last_user=long_text, last_reply="嗯，我在听。")
        hint = build_session_handoff_hint(history, NOW, user_message="小星姐，在吗")
        self.assertIsNotNone(hint)
        self.assertIn("…", hint)
        self.assertNotIn(long_text, hint)

    def test_hint_without_assistant_reply(self):
        history = [msg("user", "我明天要去参加活动", NOW - 3 * 3600)]
        hint = build_session_handoff_hint(history, NOW, user_message="小星姐，在吗")
        self.assertIsNotNone(hint)
        self.assertIn("知夏说“我明天要去参加活动”", hint)
        self.assertNotIn("你回了", hint)

    def test_skips_ack_only_and_pure_time_queries(self):
        ts = NOW - 3 * 3600
        for last_user in ("好的，我知道了", "嗯嗯", "哈哈", "现在几点钟了？", "今天星期几"):
            with self.subTest(last_user=last_user):
                history = [
                    msg("user", "我明天要去参加活动", ts - 300),
                    msg("assistant", "活动怎么样，还顺利吗？", ts - 290),
                    msg("user", last_user, ts - 10),
                    msg("assistant", "嗯，知道就好。", ts),
                ]
                hint = build_session_handoff_hint(history, NOW, user_message="小星姐，中午好啊")
                self.assertIsNotNone(hint)
                self.assertIn("我明天要去参加活动", hint)
                self.assertNotIn(last_user, hint)

    def test_returns_none_when_only_ack_or_pure_time_history(self):
        ts = NOW - 3 * 3600
        for last_user in ("好的，我知道了", "现在几点钟了？"):
            with self.subTest(last_user=last_user):
                history = [
                    msg("user", "嗯嗯", ts - 60),
                    msg("assistant", "嗯，我在。", ts - 50),
                    msg("user", last_user, ts - 10),
                    msg("assistant", "嗯，知道就好。", ts),
                ]
                self.assertIsNone(
                    build_session_handoff_hint(history, NOW, user_message="小星姐，中午好啊")
                )

    def test_keeps_short_messages_with_real_content_or_emotion(self):
        ts = NOW - 3 * 3600
        for last_user, reply in (
            ("好，那我明天就按照你说的方法试试。", "好呀，明天试完跟我说说。"),
            ("知道了，不过我还是有点担心。", "担心什么呀，跟我说说。"),
            ("明天下午三点要去面试，现在几点了？", "现在晚上七点五十二分，明天面试别熬太晚。"),
        ):
            with self.subTest(last_user=last_user):
                history = [
                    msg("user", last_user, ts - 10),
                    msg("assistant", reply, ts),
                ]
                hint = build_session_handoff_hint(history, NOW, user_message="小星姐，中午好啊")
                self.assertIsNotNone(hint)
                self.assertIn(last_user[:8], hint)


if __name__ == "__main__":
    unittest.main()
