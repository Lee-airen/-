"""
阶段 0：记忆上下文旧行为回归基线。

目的：在抽取 memory_context.py 之前，把现有“记忆 → 上下文”的行为钉死：
  - MemoryManager.retrieve 的 bigram/槽位提示/过期过滤/上限；
  - ChatEngine._get_other_memories 的固定档案过滤、去重、上限 8；
  - proactive_recall（主动想起）的跳过规则、相关触发、节奏触发、冷却；
  - session_handoff（跨会话接续）的 2h/7d 阈值、过滤规则与提示文本；
  - _build_messages 里记忆相关系统块（资料卡 / 回忆提示 / 接续提示）与 grounding_text 快照。

本文件只固定现状，不改变任何生产行为。
"""

import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from chat_engine import ChatEngine  # noqa: E402
from persona import SHANGHAI_TZ  # noqa: E402
from proactive_recall import (  # noqa: E402
    RECALL_CADENCE_TURNS,
    build_proactive_recall_hint,
    select_recall_fact,
)
from session_handoff import (  # noqa: E402
    HANDOFF_GAP_SECONDS,
    HANDOFF_MAX_AGE_SECONDS,
    build_session_handoff_hint,
)

# 固定时刻：2026-12-25 21:30（上海），避免接续/问候等随时钟漂移
FIXED_NOW = datetime(2026, 12, 25, 21, 30, tzinfo=SHANGHAI_TZ)
FIXED_TS = FIXED_NOW.timestamp()

EXPECTED_RECALL_HINT = (
    "- 你记得知夏之前提过：约定：周末一起看电影。如果和现在聊的接得上，可以自然提一句；"
    "接不上就放在心里，别为了提而提。"
)
EXPECTED_HANDOFF_HINT = (
    "- 上次（今天早些时候）你们聊到：知夏说“我明天要去参加活动”，你回了“活动怎么样，还顺利吗？”。"
    "现在是隔了一段时间后的新一轮，如果接得上，可以像平时一样顺口问一句后来怎么样了，或者自然提一句；"
    "接不上、或者对方不想接着聊，就顺着眼前的话说，别像在复述聊天记录。"
)


class MemoryContextBaselineTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(os.environ, {"XIAOXING_ENABLE_MEM0": "0"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.data_dir = tempfile.mkdtemp(prefix="xx-mem-baseline-")
        self.addCleanup(shutil.rmtree, self.data_dir, True)
        self.engine = ChatEngine(
            api_key="test-key",
            data_dir=self.data_dir,
            relationship_classifier=self._keep_relationship_status,
        )
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")

    @staticmethod
    def _keep_relationship_status(current_status, _message):
        return {"next_status": current_status, "confidence": "low", "reason": "test default"}

    def _freeze_time(self, hour=21, minute=30):
        fixed = datetime(2026, 12, 25, hour, minute, tzinfo=SHANGHAI_TZ)

        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed if tz is None else fixed.astimezone(tz)

        patcher = mock.patch("chat_engine.datetime", _FixedDatetime)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fixed

    def _seed_standard_facts(self, uid="u1"):
        mm = self.engine.memory_manager
        mm.set_single_fact(uid, "name", "林知夏", raw="我叫林知夏", origin="user_message")
        mm.set_single_fact(uid, "location", "上海", raw="我住在上海", origin="user_message")
        mm.set_single_fact(uid, "hometown", "苏州", raw="我老家在苏州", origin="user_message")
        mm.set_single_fact(uid, "year", "2026", raw="系统自动维护", origin="system_auto")
        mm.store_llm_facts(
            uid,
            [
                {"slot": "goal", "value": "准备 CCF CSP"},
                {"slot": "agreement", "value": "周末一起看电影"},
                {"slot": "pet", "value": "小猫颜料"},
                {"slot": "hobby", "value": "打篮球"},
                {"slot": "hobby", "value": "弹吉他"},
                {"slot": "school", "value": "西电通信工程"},
                {"slot": "family", "value": "室友叫阿哲"},
                {"slot": "recent_event", "value": "周五回家", "expires_at": time.time() + 3 * 86400},
                {"slot": "dislike", "value": "香菜"},
                {"slot": "job", "value": "实习"},
            ],
            # 直接注入已结构化的基线，不伪造一条不含目标的用户原话。
        )

    # ===== 1. MemoryManager.retrieve 基线 =====

    def test_retrieve_baseline_keyword_slot_hints_and_expiry(self):
        self._seed_standard_facts("u1")
        mm = self.engine.memory_manager

        # 词面重合 + 槽位提示：“准备”→goal、“最近”→recent_event，两条都命中（同分按写入顺序）
        self.assertEqual(
            mm.retrieve("u1", "我最近在准备 CCF CSP", limit=8),
            ["计划：准备 CCF CSP", "近期事件：周五回家"],
        )
        # 槽位提示加权：query 含“目标” → 即使没有词面重合也能召回 goal
        self.assertEqual(
            mm.retrieve("u1", "我的目标是什么", limit=8),
            ["计划：准备 CCF CSP"],
        )
        # 已知基线缺口（关键词盲区）：语义相近但无 bigram/槽位提示重合 → 召回为空；
        # 这是 P0-3 评测要追踪的“相关记忆未被召回”基线，不在此处修。
        self.assertEqual(mm.retrieve("u1", "还记得我在忙的那个认证吗", limit=8), [])

        # 过期事件不参与召回/列表
        mm.store_llm_facts(
            "u1",
            [{"slot": "recent_event", "value": "过期事件示例", "expires_at": time.time() - 60}],
            raw="过期测试",
        )
        self.assertNotIn("近期事件：过期事件示例", mm.retrieve("u1", "过期事件示例", limit=8))
        self.assertNotIn(
            "近期事件：过期事件示例",
            [item["memory"] for item in mm.get_all_memories("u1")],
        )

        # limit 生效
        self.assertLessEqual(len(mm.retrieve("u1", "目标 约定 爱好 宠物", limit=2)), 2)

    # ===== 2. _get_other_memories 基线 =====

    def test_get_other_memories_filters_fixed_slots_and_caps_eight(self):
        self._seed_standard_facts("u1")
        # 精确命中 + 固定档案槽位（名字/现居地/老家/年份）被过滤
        self.assertEqual(
            self.engine._get_other_memories("u1", "我最近在准备 CCF CSP"),
            ["计划：准备 CCF CSP", "近期事件：周五回家"],
        )
        # 混合查询：固定档案前缀一律不出现
        mixed = self.engine._get_other_memories("u1", "林知夏 上海 苏州 2026 打篮球")
        self.assertNotIn("名字：林知夏", mixed)
        self.assertNotIn("现居地：上海", mixed)
        self.assertNotIn("老家：苏州", mixed)
        self.assertNotIn("年份：2026", mixed)
        self.assertIn("喜好：打篮球", mixed)

        # 关键词盲区基线：语义相关但无 bigram/槽位提示重合 → 空
        self.assertEqual(self.engine._get_other_memories("u1", "还记得我在忙的那个认证吗"), [])

        # 上限 8：10 条都命中“画画”时只返回 8 条
        mm = self.engine.memory_manager
        mm.store_llm_facts(
            "u2",
            [{"slot": "hobby", "value": f"画画{cn}"} for cn in "一二三四五六七八九十"],
            raw="上限测试",
        )
        capped = self.engine._get_other_memories("u2", "我最近在画画")
        self.assertEqual(len(capped), 8)
        self.assertTrue(all(item.startswith("喜好：画画") for item in capped))

    # ===== 3. 主动想起（proactive_recall）基线 =====

    def test_proactive_recall_selection_and_hint_baseline(self):
        self._seed_standard_facts("u1")
        facts = self.engine.memory_manager.get_all_memories("u1")

        # 相关触发：当前话题与“约定：周末一起看电影”有词面重合
        picked = select_recall_fact(facts, "我周末想去看电影", history=[], other_memories=[], turn_count=1)
        self.assertIsNotNone(picked)
        fact, reason = picked
        self.assertEqual(fact["slot"], "agreement")
        self.assertEqual(reason, "related")
        self.assertEqual(
            build_proactive_recall_hint(facts, "我周末想去看电影", history=[], other_memories=[], turn_count=1),
            "- 你记得知夏提过：约定：周末一起看电影。他刚才的话正好挨着这件事，可以自然顺口带一句，"
            "像忽然想起来那样；别像在复述档案，也别硬扯。",
        )

        # 固定档案槽位（名字/现居地/老家/年份）不会被主动想起
        for item in facts:
            if item["slot"] in {"name", "location", "hometown", "year"}:
                self.assertIsNone(
                    select_recall_fact([item], "林知夏 上海 苏州 2026", history=[], turn_count=6)
                )

        # 已在检索结果（other_memories）里的不重复提醒
        self.assertIsNone(
            select_recall_fact(
                facts, "我周末想去看电影", history=[],
                other_memories=["约定：周末一起看电影"], turn_count=1,
            )
        )
        # 最近对话里刚提过的不再提
        self.assertIsNone(
            select_recall_fact(
                facts, "我周末想去看电影",
                history=[{"role": "user", "content": "我们周末一起看电影吧"}],
                other_memories=[], turn_count=1,
            )
        )

        # 节奏触发：每 RECALL_CADENCE_TURNS 轮用户消息；优先 agreement/recent_event/goal
        picked = select_recall_fact(facts, "今天天气不错", history=[], other_memories=[], turn_count=RECALL_CADENCE_TURNS)
        self.assertIsNotNone(picked)
        self.assertEqual(picked[0]["slot"], "agreement")
        self.assertEqual(picked[1], "periodic")
        self.assertEqual(
            build_proactive_recall_hint(
                facts, "今天天气不错", history=[], other_memories=[], turn_count=RECALL_CADENCE_TURNS
            ),
            EXPECTED_RECALL_HINT,
        )
        # 未到节奏轮次、无相关词 → 不触发
        self.assertIsNone(
            select_recall_fact(facts, "今天天气不错", history=[], other_memories=[], turn_count=1)
        )
        # 边界冷却不触发
        self.assertIsNone(
            select_recall_fact(
                facts, "我周末想去看电影", history=[], other_memories=[],
                turn_count=6, boundary_cooldown=True,
            )
        )

    def test_proactive_recall_engine_hint_baseline(self):
        self._seed_standard_facts("u1")
        self.assertEqual(
            self.engine._proactive_recall_hint(
                "u1", "我周末想去看电影", history=[], other_memories=[], turn_count=1,
                boundary_cooldown=False,
            ),
            "- 你记得知夏提过：约定：周末一起看电影。他刚才的话正好挨着这件事，可以自然顺口带一句，"
            "像忽然想起来那样；别像在复述档案，也别硬扯。",
        )
        self.assertIsNone(
            self.engine._proactive_recall_hint(
                "u1", "我周末想去看电影", history=[], other_memories=[], turn_count=1,
                boundary_cooldown=True,
            )
        )

    # ===== 4. 跨会话接续（session_handoff）基线 =====

    def test_session_handoff_baseline(self):
        now = 1_800_000_000.0  # 固定时间戳（上海时间 16:00），避免跨日漂移
        gap = 3 * 3600
        last_ts = now - gap
        history = [
            {"role": "user", "content": "我明天要去参加活动", "ts": last_ts - 10},
            {"role": "assistant", "content": "活动怎么样，还顺利吗？", "ts": last_ts},
        ]
        hint = build_session_handoff_hint(history, now, user_message="今天有点累")
        self.assertIsNotNone(hint)
        self.assertIn("上次（今天早些时候）你们聊到", hint)
        self.assertIn("知夏说“我明天要去参加活动”", hint)
        self.assertIn("你回了“活动怎么样，还顺利吗？”", hint)
        self.assertIn("别像在复述聊天记录", hint)

        # 阈值：2h 内不接续；超过 7 天不接续
        self.assertIsNone(build_session_handoff_hint(history, last_ts + HANDOFF_GAP_SECONDS, user_message="今天有点累"))
        self.assertIsNone(build_session_handoff_hint(history, last_ts + HANDOFF_MAX_AGE_SECONDS + 60, user_message="今天有点累"))
        # 冷却中不接续
        self.assertIsNone(build_session_handoff_hint(history, now, user_message="今天有点累", boundary_cooldown=True))

        # 过滤：纯确认/应答、纯问时间跳过；有内容的短消息保留
        for skipped in ("好的，我知道了", "嗯嗯", "现在几点钟了？", "今天星期几"):
            h = [
                {"role": "user", "content": "我明天要去参加活动", "ts": last_ts - 300},
                {"role": "assistant", "content": "活动怎么样，还顺利吗？", "ts": last_ts - 290},
                {"role": "user", "content": skipped, "ts": last_ts - 10},
                {"role": "assistant", "content": "嗯，知道就好。", "ts": last_ts},
            ]
            with self.subTest(skipped=skipped):
                hint = build_session_handoff_hint(h, now, user_message="今天有点累")
                self.assertIsNotNone(hint)
                self.assertIn("我明天要去参加活动", hint)
                self.assertNotIn(skipped, hint)

        for kept in ("好，那我明天就按照你说的方法试试。", "知道了，不过我还是有点担心。"):
            h = [
                {"role": "user", "content": kept, "ts": last_ts - 10},
                {"role": "assistant", "content": "嗯，我听着。", "ts": last_ts},
            ]
            with self.subTest(kept=kept):
                hint = build_session_handoff_hint(h, now, user_message="今天有点累")
                self.assertIsNotNone(hint)
                self.assertIn(kept[:8], hint)

    # ===== 5. _build_messages 记忆上下文快照 =====

    def test_build_messages_memory_context_snapshot(self):
        fixed = self._freeze_time(21, 30)
        self._seed_standard_facts("u1")
        pairs = [
            ("第一轮：今天上课有点累", "辛苦了，先歇一会儿。"),
            ("第二轮：下午要去图书馆", "去吧，记得带水。"),
            ("第三轮：晚上想早点睡", "好，别熬太晚。"),
            ("第四轮：周末有空吗", "应该有，怎么了？"),
            ("我明天要去参加活动", "活动怎么样，还顺利吗？"),
        ]
        for user_text, reply in pairs:
            self.engine._commit_history("u1", user_text, reply)
        history = self.engine._get_history("u1")
        base = fixed.timestamp() - 3 * 3600
        for index, item in enumerate(history):
            item["ts"] = base + index  # 5 轮对话都发生在 3 小时前，同一天

        messages = self.engine._build_messages("u1", "今天有点累")

        # 资料卡嵌在主系统提示词里：记忆覆盖固定默认值；本轮 query 无检索命中 → 其他偏好“暂无”
        prompt = messages[0]["content"]
        start = prompt.index("=== 用户档案")
        end = prompt.index("====", start + 5)
        profile = prompt[start:end]
        self.assertIn("- 称呼/名字：林知夏", profile)
        self.assertIn("- 现居地：上海", profile)
        self.assertIn("- 家乡/老家：苏州", profile)
        self.assertIn("  - 暂无", profile)

        # 策略中的回忆提示（节奏触发，第 6 条用户消息）与接续提示（3 小时前的新一轮）
        policy = next(
            m["content"] for m in messages
            if m["role"] == "system" and "### 可以自然想起的事" in m["content"]
        )
        self.assertIn(EXPECTED_RECALL_HINT, policy)
        self.assertIn(EXPECTED_HANDOFF_HINT, policy)

        meta = self.engine._turn_meta["u1"]
        self.assertEqual(meta["handoff_hint"], EXPECTED_HANDOFF_HINT)
        self.assertEqual(meta["greeting_prefix"], "")
        self.assertIn("称呼/名字：林知夏", meta["grounding_text"])
        self.assertIn("约定：周末一起看电影", meta["grounding_text"])
        self.assertIn("我明天要去参加活动", meta["grounding_text"])

        # 可序列化快照（P0-2 拆分后应与新实现同输入对比）
        snapshot = {
            "profile_lines": [line for line in profile.splitlines() if line.startswith("- ") or line.startswith("  - ")],
            "recall_hint": EXPECTED_RECALL_HINT,
            "handoff_hint": meta["handoff_hint"],
            "grounding_has_profile": "称呼/名字：林知夏" in meta["grounding_text"],
            "grounding_has_recall": "约定：周末一起看电影" in meta["grounding_text"],
            "grounding_has_handoff": "我明天要去参加活动" in meta["grounding_text"],
        }
        self.assertEqual(
            snapshot,
            {
                "profile_lines": ["- 称呼/名字：林知夏", "- 现居地：上海", "- 家乡/老家：苏州", "- 其他已知偏好与近况：", "  - 暂无"],
                "recall_hint": EXPECTED_RECALL_HINT,
                "handoff_hint": EXPECTED_HANDOFF_HINT,
                "grounding_has_profile": True,
                "grounding_has_recall": True,
                "grounding_has_handoff": True,
            },
        )


if __name__ == "__main__":
    unittest.main()
