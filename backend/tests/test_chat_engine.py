import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from chat_engine import (
    ChatEngine,
    ChatModelError,
    _FALLBACK_REPLY,
    _authoritative_time_text,
    _chinese_colloquial_time,
    _extract_city_reply,
    _is_pure_local_time_question,
    _split_sentences,
    _SUMMARY_SYSTEM_PROMPT,
    _LEGACY_PERSONA_CUTOFF_TS,
    _FIXED_PERSONA_CUTOFF_TS,
)
from persona import (
    build_system_prompt,
    GREETING_MESSAGES,
    GREETING_MESSAGES_BY_RELATIONSHIP,
    SHANGHAI_TZ,
)
from summary_store import SummaryStore
from response_policy import (
    DATING_GREETING_FALLBACKS,
    FACT_SAFE_FALLBACKS,
    GREETING_TAIL_FALLBACKS,
    LOW_ENERGY_FALLBACKS,
)


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-test-{uuid.uuid4().hex}"
    path.mkdir()
    return path


def summary_response(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))]
    )


class ChatEngineTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = mock.patch.dict(os.environ, {"XIAOXING_ENABLE_MEM0": "0"})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.data_dir_path = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir_path, True)
        # 默认不调用外部模型；涉及关系事件的测试会显式替换分类器返回值。
        self.engine = ChatEngine(
            api_key="test-key",
            data_dir=str(self.data_dir_path),
            relationship_classifier=self._keep_relationship_status,
        )

    @staticmethod
    def _keep_relationship_status(current_status, _message):
        return {
            "next_status": current_status,
            "confidence": "low",
            "reason": "test default: do not change",
        }

    def _freeze_time(self, hour, minute=0):
        """把 chat_engine 里的 datetime.now() 固定到 2026-12-25 的指定时刻（上海），避免问好测试随时钟漂。"""
        from zoneinfo import ZoneInfo
        fixed = datetime(2026, 12, 25, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai"))
        self.frozen_ts = fixed.timestamp()

        class _FixedDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed if tz is None else fixed.astimezone(tz)

        patcher = mock.patch("chat_engine.datetime", _FixedDatetime)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _freeze_night(self):
        self._freeze_time(21, 30)

    def _seed_history(self, pairs, start_pair=0):
        for i in range(pairs):
            n = start_pair + i
            self.engine._commit_history("u1", f"用户消息{2 * n}", f"回复{2 * n + 1}")

    def _wait_summary(self, user_id="u1", timeout=5.0):
        """等待后台摘要线程结束，避免异步断言出现竞态。"""
        thread = self.engine._summary_threads.get(user_id)
        if thread is not None:
            thread.join(timeout=timeout)

    def test_profile_card_is_in_system_prompt_and_runtime_only_keeps_time(self):
        self.engine.memory_manager.set_single_fact("u1", "name", "林知夏")
        self.engine.memory_manager.set_single_fact("u1", "location", "西安")
        self.engine.memory_manager.set_single_fact("u1", "hometown", "洛阳")
        messages = self.engine._build_messages("u1", "现在几点？")

        runtime_messages = [
            m["content"] for m in messages
            if m.get("role") == "system" and "当前本机时间" in m.get("content", "")
        ]
        self.assertEqual(len(runtime_messages), 1)
        self.assertIn(str(datetime.now().astimezone().year), runtime_messages[0])
        self.assertIn("小星本人的常住城市：上海市", runtime_messages[0])
        self.assertNotIn("=== 用户档案", runtime_messages[0])
        self.assertEqual(
            sum(message.get("content", "").count("=== 用户档案") for message in messages),
            1,
        )
        system_prompt = messages[0]["content"]
        self.assertIn("称呼/名字：林知夏", system_prompt)
        self.assertIn("现居地：西安", system_prompt)
        self.assertIn("家乡/老家：洛阳", system_prompt)
        self.assertEqual(messages[-1], {"role": "user", "content": "现在几点？"})
        self.assertEqual(
            self.engine.memory_manager.get_slot_value("u1", "year"),
            str(datetime.now().astimezone().year),
        )

    def test_city_answer_is_captured_after_weather_question(self):
        self.engine._commit_history("u1", "今天天气怎么样？", "你在哪个城市？")
        messages = self.engine._build_messages("u1", "西安")

        self.assertEqual(
            self.engine.memory_manager.get_slot_value("u1", "location"),
            "西安",
        )
        self.assertTrue(any(
            m.get("role") == "system" and "继续回答用户上一轮正在问的问题" in m.get("content", "")
            for m in messages
        ))
        self.assertTrue(any(
            m.get("role") == "system" and "现居地：西安" in m.get("content", "")
            for m in messages
        ))

    def test_profile_card_includes_other_relevant_memories(self):
        self.engine.memory_manager.store(
            "u1",
            [{"role": "user", "content": "我喜欢打篮球"}],
        )
        messages = self.engine._build_messages("u1", "我喜欢什么？")
        profile = next(
            m["content"] for m in messages
            if m.get("role") == "system" and "=== 用户档案" in m.get("content", "")
        )
        self.assertIn("喜好：打篮球", profile)

    def test_system_prompt_contains_identity_and_boundary_rules(self):
        prompt = build_system_prompt()
        self.assertIn("“你”是小星，“我”是知夏", prompt)
        self.assertIn("现在上海市的复旦大学艺术设计系读大四", prompt)
        self.assertIn("出生成长在河北省雄安新区", prompt)
        self.assertNotIn("小星没有现实中的固定城市和住址", prompt)
        self.assertIn("外部实时事实无法确认时说“我不太清楚”", prompt)

    def test_chinese_colloquial_time_and_authoritative_time_text(self):
        cases = [
            (datetime(2026, 12, 16, 21, 42, tzinfo=SHANGHAI_TZ), "晚上九点四十二分"),
            (datetime(2026, 12, 16, 0, 5, tzinfo=SHANGHAI_TZ), "凌晨零点零五分"),
            (datetime(2026, 12, 16, 8, 7, tzinfo=SHANGHAI_TZ), "上午八点零七分"),
            (datetime(2026, 12, 16, 12, 0, tzinfo=SHANGHAI_TZ), "中午十二点整"),
            (datetime(2026, 12, 16, 18, 30, tzinfo=SHANGHAI_TZ), "晚上六点三十分"),
        ]
        for moment, expected in cases:
            self.assertEqual(_chinese_colloquial_time(moment), expected)

        fixed = datetime(2026, 12, 16, 21, 42, tzinfo=SHANGHAI_TZ)
        text = _authoritative_time_text(fixed)
        self.assertIn("2026-12-16 星期三 21:42", text)
        self.assertIn("晚上九点四十二分", text)

    def test_runtime_context_contains_authoritative_time_and_guardrails(self):
        fixed = datetime(2026, 12, 16, 21, 42, tzinfo=SHANGHAI_TZ)
        context = self.engine._runtime_context(fixed)
        self.assertIn("当前本机时间 2026-12-16 星期三 21:42", context)
        self.assertIn("晚上九点四十二分", context)
        self.assertIn("禁止沿用、复读或据此猜测当前时间", context)
        self.assertIn("纯本地时间问题不要联网搜索", context)
        self.assertIn("不要把九点多说成“快十点半”", context)

    def test_pure_local_time_question_detection(self):
        for text in (
            "小星，现在几点钟了",
            "几点钟？",
            "现在几点了",
            "现在是什么时间",
            "小星，你知道现在几点了吗",
            "今天几号",
            "今天星期几",
        ):
            self.assertTrue(_is_pure_local_time_question(text), text)

        for text in (
            "现在几点，西安天气怎么样？",
            "今天天气怎么样",
            "帮我查一下新闻",
            "你好",
        ):
            self.assertFalse(_is_pure_local_time_question(text), text)

    def test_time_question_includes_extra_guard_and_calls_model_without_tools(self):
        messages = self.engine._build_messages("u1", "现在几点？")
        self.assertTrue(
            any(
                m.get("role") == "system" and "本轮是纯本地时间问题" in m.get("content", "")
                for m in messages
            )
        )
        self.assertEqual(messages[-1], {"role": "user", "content": "现在几点？"})

        fake_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="现在是晚上九点四十二分。"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=fake_response,
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "现在几点？")

        self.assertEqual(reply, "现在是晚上九点四十二分。")
        self.assertEqual(create.call_count, 1)
        self.assertNotIn("tools", create.call_args.kwargs)
        time_context = next(
            m.get("content", "")
            for m in messages
            if m.get("role") == "system" and "当前本机时间" in m.get("content", "")
        )
        self.assertIn(datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d"), time_context)
        self.assertIn("必须严格以这里的时间为准", time_context)

    def test_time_question_stream_calls_model_without_tools(self):
        chunk = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="晚上九点四十二分。"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=iter([chunk]),
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = "".join(self.engine.chat_stream("u1", "几点钟？"))

        self.assertEqual(reply, "晚上九点四十二分。")
        self.assertEqual(create.call_count, 1)
        self.assertNotIn("tools", create.call_args.kwargs)

    def test_mixed_time_and_weather_question_keeps_web_search_tools(self):
        fake_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="今天有点冷。"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=fake_response,
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            self.engine.chat("u1", "现在几点，西安天气怎么样？")

        self.assertEqual(create.call_args.kwargs["tools"], [{"type": "deepseek_web_search"}])

    def test_summary_prompt_enforces_entity_roles(self):
        self.assertIn("禁止使用“我”“你”“咱”", _SUMMARY_SYSTEM_PROMPT)
        self.assertIn("小星和小星聊天", _SUMMARY_SYSTEM_PROMPT)
        self.assertIn("摘要只记录聊天事实，不管理当前关系状态", _SUMMARY_SYSTEM_PROMPT)
        self.assertIn("不要因为一句玩笑就写成表白或交往", _SUMMARY_SYSTEM_PROMPT)
        self.assertIn("过时状态判断，直接删去", _SUMMARY_SYSTEM_PROMPT)

    def test_legacy_a_replies_are_hidden_from_model_context(self):
        history = self.engine._get_history("u1")
        old_ts = _LEGACY_PERSONA_CUTOFF_TS - 100
        history.extend([
            {"role": "user", "content": "你住在哪里？", "ts": old_ts},
            {
                "role": "assistant",
                "content": "小星没有现实里固定的住址，就待在这段聊天里。",
                "ts": old_ts + 1,
            },
            {
                "role": "assistant",
                "content": "小星常住上海市。",
                "ts": _LEGACY_PERSONA_CUTOFF_TS + 100,
            },
        ])
        _, pending = self.engine._history_for_model("u1")
        contents = [message["content"] for message in pending]
        self.assertNotIn("小星没有现实里固定的住址，就待在这段聊天里。", contents)
        self.assertIn("小星常住上海市。", contents)

    def test_legacy_a_reply_is_excluded_from_summary_prompt(self):
        self._seed_history(30)
        history = self.engine._get_history("u1")
        history[1]["content"] = "小星没有现实里固定的住址，就待在这段聊天里。"
        history[1]["ts"] = _LEGACY_PERSONA_CUTOFF_TS - 100
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("新摘要"),
        ) as create:
            self.engine._history_for_model("u1")
            self._wait_summary()

        prompt = create.call_args.kwargs["messages"][1]["content"]
        self.assertNotIn("小星没有现实里固定的住址", prompt)

    def test_old_relationship_replies_are_hidden_but_xiongan_home_is_not(self):
        history = self.engine._get_history("u1")
        old_ts = _FIXED_PERSONA_CUTOFF_TS - 100
        history.extend([
            {
                "role": "assistant",
                "content": "你好，我是小星。第一次见面，慢慢聊就好。",
                "ts": old_ts,
            },
            {
                "role": "assistant",
                "content": "请自重，我们只是普通朋友。",
                "ts": old_ts + 1,
            },
            {
                "role": "assistant",
                "content": "我现在在上海读大四，放假的时候我会回雄安看看。",
                "ts": old_ts + 2,
            },
            {
                "role": "assistant",
                "content": "知夏，你来啦？今天过得怎么样？",
                "ts": _FIXED_PERSONA_CUTOFF_TS + 100,
            },
        ])
        _, pending = self.engine._history_for_model("u1")
        contents = [message["content"] for message in pending]
        self.assertNotIn("你好，我是小星。第一次见面，慢慢聊就好。", contents)
        self.assertNotIn("请自重，我们只是普通朋友。", contents)
        self.assertIn("我现在在上海读大四，放假的时候我会回雄安看看。", contents)
        self.assertIn("知夏，你来啦？今天过得怎么样？", contents)

    def test_city_answer_is_captured_after_general_location_question(self):
        self.engine._commit_history("u1", "你知道我现在在哪个城市吗", "你在哪个城市呀？")
        messages = self.engine._build_messages("u1", "西安市长安区哦")

        self.assertEqual(
            self.engine.memory_manager.get_slot_value("u1", "location"),
            "西安市长安区",
        )
        self.assertTrue(any(
            m.get("role") == "system" and "继续回答用户上一轮正在问的问题" in m.get("content", "")
            for m in messages
        ))

    def test_hometown_answer_is_captured_after_hometown_question(self):
        self.engine._commit_history("u1", "你知道我老家是哪里的吗", "你老家在哪个城市？")
        messages = self.engine._build_messages("u1", "洛阳")

        self.assertEqual(self.engine.memory_manager.get_slot_value("u1", "hometown"), "洛阳")
        self.assertIsNone(self.engine.memory_manager.get_slot_value("u1", "location"))
        self.assertTrue(any(
            m.get("role") == "system" and "用户刚回答的老家是：洛阳" in m.get("content", "")
            for m in messages
        ))

    def test_city_answer_is_not_captured_without_city_question(self):
        self.engine._commit_history("u1", "你好", "今天天气不错")
        self.engine._build_messages("u1", "西安")
        self.assertIsNone(self.engine.memory_manager.get_slot_value("u1", "location"))

    def test_city_reply_extraction(self):
        self.assertEqual(_extract_city_reply("西安"), "西安")
        self.assertEqual(_extract_city_reply("我住在西安"), "西安")
        self.assertEqual(_extract_city_reply("我在西安市"), "西安市")
        self.assertEqual(_extract_city_reply("西安市长安区哦"), "西安市长安区")
        self.assertEqual(_extract_city_reply("New York"), "New York")
        self.assertIsNone(_extract_city_reply("西安天气怎么样"))
        self.assertIsNone(_extract_city_reply("不知道"))

    def test_chat_uses_flash_and_web_search_tools(self):
        fake_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="今天挺晴的"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=fake_response,
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "今天天气怎么样")

        self.assertEqual(reply, "今天挺晴的")
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["model"], "deepseek-flash")
        self.assertEqual(kwargs["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})
    def test_chat_persists_structured_facts_before_async_semantic_layer(self):
        fake_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="记住啦"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=fake_response,
        ), mock.patch.object(self.engine, "_store_memory_async") as async_store:
            reply = self.engine.chat("u1", "我叫林知夏，我喜欢画画")

        self.assertEqual(reply, "记住啦")
        self.assertEqual(self.engine.memory_manager.get_slot_value("u1", "name"), "林知夏")
        self.assertIn(
            ("hobby", "画画"),
            [
                (item["slot"], item["memory"].split("：", 1)[-1])
                for item in self.engine.memory_manager.get_all_memories("u1")
            ],
        )
        async_store.assert_called_once()

    def test_chat_stream_persists_structured_facts_in_finally(self):
        chunk = SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="好"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=iter([chunk]),
        ), mock.patch.object(self.engine, "_store_memory_async"):
            reply = "".join(self.engine.chat_stream("u1", "我叫林知夏，我喜欢画画"))

        self.assertEqual(reply, "好")
        self.assertEqual(self.engine.memory_manager.get_slot_value("u1", "name"), "林知夏")

    def test_memory_async_layer_is_skipped_when_mem0_is_off(self):
        with mock.patch("chat_engine.threading.Thread") as thread_cls:
            self.engine._store_memory_async("u1", "你好", "你好呀")
        thread_cls.assert_not_called()

    def test_engine_settings_defaults_and_update(self):
        self.assertEqual(self.engine.get_settings("u1")["font_size"], "medium")
        updated = self.engine.update_settings(
            "u1",
            {
                "font_size": "large",
                "send_key": "ctrl_enter",
                "show_avatar_stage": False,
                "reduced_motion": True,
            },
        )
        self.assertEqual(updated["font_size"], "large")
        self.assertEqual(updated["send_key"], "ctrl_enter")
        self.assertFalse(updated["show_avatar_stage"])
        self.assertTrue(updated["reduced_motion"])
        self.assertEqual(self.engine.get_settings("u1"), updated)

    def test_emotion_context_is_injected_and_reset_with_history(self):
        messages = self.engine._build_messages("u1", "小星，我喜欢你")
        self.assertTrue(
            any(
                m.get("role") == "system"
                and "小星当前心情：害羞（略微）" in m.get("content", "")
                and "本轮用户情绪参考：亲昵" in m.get("content", "")
                and "要真诚地接受他的亲近" in m.get("content", "")
                for m in messages
            )
        )
        meta = self.engine.get_emotion("u1")
        self.assertEqual(meta["mood"], "shy")
        self.assertEqual(meta["user_emotion_ref"]["label"], "affectionate")

        self.engine.clear_history("u1")
        meta = self.engine.get_emotion("u1")
        self.assertEqual(meta["mood"], "calm")
        self.assertEqual(meta["user_emotion_ref"]["label"], "neutral")

    def test_session_turn_count_uses_30_minute_gap(self):
        history = [
            {"role": "user", "content": "a", "ts": 1000.0},
            {"role": "assistant", "content": "b", "ts": 1060.0},
            {"role": "user", "content": "c", "ts": 4000.0},
            {"role": "assistant", "content": "d", "ts": 4060.0},
        ]
        self.assertEqual(self.engine._count_session_user_turns(history, 4100.0), 1)
        self.assertEqual(self.engine._count_session_user_turns(history, 6000.0), 0)

    def test_chat_api_failure_returns_fallback_without_technical_text(self):
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=RuntimeError("network down"),
        ):
            reply = self.engine.chat("u1", "最近有什么新闻")
        self.assertEqual(reply, _FALLBACK_REPLY)
        self.assertNotIn("network down", reply)

    def test_stream_uses_flash_tools_and_does_not_forward_tool_events(self):
        empty_delta = SimpleNamespace(content=None)
        fake_chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=empty_delta, server_tool_event={"type": "call_started"})]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="你"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="好"))]),
        ]
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=iter(fake_chunks),
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = "".join(self.engine.chat_stream("u1", "今天天气怎么样"))

        self.assertEqual(reply, "你好")
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["model"], "deepseek-flash")
        self.assertEqual(kwargs["tools"], [{"type": "deepseek_web_search"}])
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})
    def test_summary_triggers_at_60_and_persists(self):
        self._seed_history(30)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("较早摘要"),
        ) as create:
            # 摘要改到后台线程：本轮先用最近 40 条原文兜底（是否已写完取决于线程调度）
            _, pending = self.engine._history_for_model("u1")
            self.assertEqual(len(pending), 40)
            self._wait_summary()
            # 摘要完成后下一轮生效
            summary, pending = self.engine._history_for_model("u1")

        self.assertEqual(summary, "较早摘要")
        self.assertEqual(len(pending), 40)
        self.assertEqual(pending[0]["content"], "用户消息20")
        self.assertEqual(pending[-1]["content"], "回复59")
        info = self.engine._summary_store.get("u1")
        self.assertEqual(info["summary"], "较早摘要")
        self.assertEqual(info["covered_ts"], self.engine._get_history("u1")[19]["ts"])

        reopened = SummaryStore(data_dir=str(self.data_dir_path))
        self.assertEqual(reopened.get("u1")["summary"], "较早摘要")
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["model"], "deepseek-flash")
        self.assertNotIn("tools", kwargs)
        self.assertEqual(kwargs["extra_body"], {"thinking": {"type": "disabled"}})

    def test_summary_is_injected_before_recent_history(self):
        self._seed_history(30)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("较早摘要"),
        ):
            self.engine._history_for_model("u1")
            self._wait_summary()
            messages = self.engine._build_messages("u1", "继续")

        summary_index = next(
            i for i, message in enumerate(messages)
            if "较早对话摘要" in message.get("content", "")
        )
        self.assertIn("较早摘要", messages[summary_index]["content"])
        self.assertIn("一律以当前主提示词为准", messages[summary_index]["content"])
        self.assertEqual(messages[summary_index + 1]["content"], "用户消息20")
        self.assertEqual(messages[-2]["role"], "system")
        self.assertEqual(messages[-1], {"role": "user", "content": "继续"})

    def test_summary_updates_incrementally_with_previous_summary(self):
        self._seed_history(30)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response("摘要一"), summary_response("摘要二")],
        ) as create:
            self.engine._history_for_model("u1")
            self._wait_summary()
            self._seed_history(10, start_pair=30)
            self.engine._history_for_model("u1")
            self._wait_summary()
            summary, pending = self.engine._history_for_model("u1")

        self.assertEqual(summary, "摘要二")
        self.assertEqual(len(pending), 40)
        self.assertEqual(pending[0]["content"], "用户消息40")
        self.assertEqual(create.call_count, 2)
        second_prompt = create.call_args_list[1].kwargs["messages"][1]["content"]
        self.assertIn("摘要一", second_prompt)
        self.assertIn("用户消息20", second_prompt)

    def test_summary_failure_keeps_old_summary_and_recent_40(self):
        self._seed_history(30)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response("旧摘要"), RuntimeError("summary down")],
        ):
            self.engine._history_for_model("u1")
            self._wait_summary()
            self._seed_history(10, start_pair=30)
            self.engine._history_for_model("u1")
            self._wait_summary()
            messages = self.engine._build_messages("u1", "继续")

        self.assertEqual(self.engine._summary_store.get("u1")["summary"], "旧摘要")
        summary_index = next(
            i for i, message in enumerate(messages)
            if "较早对话摘要" in message.get("content", "")
        )
        self.assertIn("旧摘要", messages[summary_index]["content"])
        contents = [message.get("content", "") for message in messages]
        self.assertIn("用户消息40", contents)
        self.assertNotIn("用户消息20", contents)

    def test_clear_history_clears_summary(self):
        self._seed_history(30)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("较早摘要"),
        ):
            self.engine._history_for_model("u1")
            self._wait_summary()

        self.assertIsNotNone(self.engine._summary_store.get("u1"))
        self.engine.clear_history("u1")
        self.assertIsNone(self.engine._summary_store.get("u1"))
        self.assertEqual(self.engine._history.load("u1"), [])

    def test_summary_not_triggered_before_60(self):
        self._seed_history(29)
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("不应生成"),
        ) as create:
            summary, pending = self.engine._history_for_model("u1")

        self.assertEqual(summary, "")
        self.assertEqual(len(pending), 58)
        create.assert_not_called()

    def test_new_user_gets_fixed_close_relationship_not_stage(self):
        messages = self.engine._build_messages("new_user", "你好呀，今天过得怎么样？")
        prompt = messages[0]["content"]
        state = self.engine.persona_state.get("new_user")
        self.assertEqual(state["cooldown_turns"], 0)
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})
        self.assertIn("从小一起长大的青梅竹马", prompt)
        self.assertNotIn("初识阶段", prompt)
        self.assertNotIn("熟悉阶段", prompt)
        self.assertNotIn("挚友阶段", prompt)
        self.assertIn(self.engine.get_greeting("new_user"), GREETING_MESSAGES)

    def test_greeting_never_uses_old_relationship_stage_data(self):
        self.engine.persona_state.save("u1", {
            "relationship_stage": "close_friend",
            "valid_turns": 200,
            "active_dates": ["2026-12-01", "2026-12-18"],
            "cooldown_turns": 0,
        })
        state = self.engine.persona_state.get("u1")
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})
        for _ in range(12):
            self.assertIn(self.engine.get_greeting("u1"), GREETING_MESSAGES)
        self.assertNotIn("第一次见面", self.engine.get_greeting("u1"))

    def test_clear_history_preserves_fixed_persona_and_long_term_memory(self):
        self.engine.memory_manager.set_single_fact("u1", "name", "林知夏")
        self.engine.memory_manager.store(
            "u1", [{"role": "user", "content": "我喜欢画画"}]
        )
        self.engine.persona_state.save("u1", {"cooldown_turns": 2})
        self.engine.clear_history("u1")
        state = self.engine.persona_state.get("u1")
        self.assertEqual(state["cooldown_turns"], 0)
        self.assertEqual(set(state), {"cooldown_turns", "updated_at"})
        self.assertEqual(self.engine._get_history("u1"), [])
        self.assertEqual(
            self.engine.memory_manager.get_slot_value("u1", "name"),
            "林知夏",
        )
        self.assertIn(
            ("hobby", "画画"),
            [
                (item["slot"], item["memory"].split("：", 1)[-1])
                for item in self.engine.memory_manager.get_all_memories("u1")
            ],
        )
        prompt = self.engine._build_messages("u1", "你好")[0]["content"]
        self.assertIn("青梅竹马", prompt)
        self.assertIn("复旦大学艺术设计系读大四", prompt)
        self.assertNotIn("边界保护模式", prompt)
        self.assertIn(self.engine.get_greeting("u1"), GREETING_MESSAGES)

    def test_clear_memories_preserves_fixed_persona_and_canonical_profile(self):
        self.engine.memory_manager.set_single_fact("u1", "name", "临时名字")
        self.engine.memory_manager.set_single_fact("u1", "location", "北京")
        self.engine.persona_state.save("u1", {"cooldown_turns": 2})
        result = self.engine.clear_memories("u1")
        self.assertEqual(result["memory"], "ok")
        self.assertEqual(result["history"], "ok")
        self.assertEqual(result["persona"], "preserved")
        self.assertEqual(result["cooldown"], "reset")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 0)
        self.assertIsNone(self.engine.memory_manager.get_slot_value("u1", "name"))
        self.assertIsNone(self.engine.memory_manager.get_slot_value("u1", "location"))

        messages = self.engine._build_messages("u1", "你还记得我吗？")
        system_prompt = messages[0]["content"]
        self.assertIn("青梅竹马", system_prompt)
        self.assertIn("复旦大学艺术设计系读大四", system_prompt)
        self.assertIn("称呼/名字：知夏", system_prompt)
        self.assertIn("现居地：西安（就读于西安电子科技大学）", system_prompt)
        self.assertIn("河北省雄安新区（与小星同村）", system_prompt)
        self.assertNotIn("称呼/名字：临时名字", system_prompt)

    def test_canonical_user_profile_is_default_and_memory_can_override(self):
        messages = self.engine._build_messages("new_user", "你好")
        system_prompt = messages[0]["content"]
        self.assertIn("称呼/名字：知夏", system_prompt)
        self.assertIn("现居地：西安（就读于西安电子科技大学）", system_prompt)
        self.assertEqual(
            self.engine.memory_manager.get_slot_value("new_user", "name"),
            None,
        )

        self.engine.memory_manager.set_single_fact("new_user", "name", "林知夏")
        self.engine.memory_manager.set_single_fact("new_user", "location", "北京")
        self.engine.memory_manager.set_single_fact("new_user", "hometown", "洛阳")
        messages = self.engine._build_messages("new_user", "你好")
        system_prompt = messages[0]["content"]
        self.assertIn("称呼/名字：林知夏", system_prompt)
        self.assertIn("现居地：北京", system_prompt)
        self.assertIn("家乡/老家：洛阳", system_prompt)
        self.assertNotIn("现居地：西安（就读于西安电子科技大学）", system_prompt)

    def test_fixed_biography_is_not_stored_as_user_memory(self):
        self.engine._build_messages("new_user", "你好")
        for slot in ("name", "age", "location", "hometown", "job", "hobby", "pet"):
            with self.subTest(slot=slot):
                self.assertIsNone(
                    self.engine.memory_manager.get_slot_value("new_user", slot)
                )

    def test_relevant_biography_detail_reaches_main_prompt(self):
        plain = self.engine._build_messages("u1", "你好")[0]["content"]
        self.assertNotIn("睫毛纤长", plain)
        detailed = self.engine._build_messages("u1", "你的眼睛是什么样子？")[0]["content"]
        self.assertIn("本轮话题相关的详细设定", detailed)
        self.assertIn("睫毛纤长", detailed)

    def test_boundary_trigger_sets_temporary_cooldown_not_stranger(self):
        self.engine._commit_history(
            "u1",
            "你住上海哪个区？",
            "具体住址就不暴露啦，那是我的隐私，不方便告诉你。",
        )
        messages = self.engine._build_messages("u1", "你住上海哪个区？")
        state = self.engine.persona_state.get("u1")
        self.assertEqual(state["cooldown_turns"], 3)
        prompt = messages[0]["content"]
        self.assertIn("边界保护模式", prompt)
        self.assertIn("固定人物档案", prompt)
        self.assertIn("青梅竹马", prompt)
        self.assertNotIn("当前关系阶段：初识阶段", prompt)
        self.assertNotIn("当前关系阶段：熟悉阶段", prompt)

        # 触发当轮与后续三轮是克制语气，再下一轮自然恢复亲近。
        for expected in (2, 1, 0):
            messages = self.engine._build_messages("u1", "我知道了，谢谢你。")
            self.assertIn("边界保护模式", messages[0]["content"])
            self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], expected)
        messages = self.engine._build_messages("u1", "今天天气怎么样？")
        self.assertNotIn("边界保护模式", messages[0]["content"])
        self.assertIn("青梅竹马", messages[0]["content"])

    def test_clear_history_clears_cooldown_but_keeps_affection(self):
        self.engine.persona_state.save("u1", {"cooldown_turns": 2})
        messages = self.engine._build_messages("u1", "我喜欢你，周末一起吃饭吧")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 1)
        self.assertIn("边界保护模式", messages[0]["content"])
        self.engine.clear_history("u1")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 0)
        messages = self.engine._build_messages("u1", "小星姐，我喜欢你")
        prompt = messages[0]["content"]
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 0)
        self.assertNotIn("边界保护模式", prompt)
        self.assertIn("青梅竹马", prompt)
        self.assertIn("真心快乐地接受", prompt)
        combined = "\n".join(
            message.get("content", "")
            for message in messages
            if message.get("role") == "system"
        )
        self.assertIn("小星当前心情：害羞（略微）", combined)
        self.assertIn("要真诚地接受他的亲近", combined)

    def test_affection_does_not_trigger_boundary_cooldown(self):
        messages = self.engine._build_messages("u1", "小星姐，我喜欢你，周末一起吃饭吧")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 0)
        prompt = messages[0]["content"]
        self.assertNotIn("边界保护模式", prompt)
        self.assertIn("青梅竹马", prompt)
        self.assertEqual(self.engine.get_emotion("u1")["mood"], "shy")

    def test_art_desecration_reaches_prompt_as_quiet_anger(self):
        messages = self.engine._build_messages("u1", "艺术就是赚钱的工具，别谈什么理想。")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 0)
        self.assertEqual(self.engine.get_emotion("u1")["mood"], "upset")
        combined = "\n".join(
            message.get("content", "")
            for message in messages
            if message.get("role") == "system"
        )
        self.assertIn("小星当前心情：生气（略微）", combined)
        self.assertIn("不会大吵大闹", combined)
        self.assertIn("艺术是理想的、自由的、纯粹的", combined)
        self.assertNotIn("边界保护模式", messages[0]["content"])
    # ===== 关系进展里程碑集成测试 =====

    def _set_relationship_decision(self, next_status, confidence="high"):
        self.engine._relationship_classifier_override = mock.Mock(
            return_value={
                "next_status": next_status,
                "confidence": confidence,
                "reason": "test classification",
            }
        )
        return self.engine._relationship_classifier_override

    def test_confession_moves_state_to_dating_and_marks_transition_turn(self):
        classifier = self._set_relationship_decision("dating")
        text = "小星姐，我喜欢你，我想和你在一起。"
        messages = self.engine._build_messages("u1", text)
        classifier.assert_called_once_with("secret_crush", text)

        entry = self.engine.relationship_state.get("u1")
        self.assertEqual(entry["status"], "dating")
        self.assertEqual(entry["reason"], "explicit_confession")
        # 关系进展保留，私密原话不再复制到关系状态文件。
        self.assertEqual(entry["evidence"], "")
        state_file = self.data_dir_path / "relationship_state.json"
        self.assertNotIn(text, state_file.read_text(encoding="utf-8"))
        prompt = messages[0]["content"]
        self.assertIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", prompt)
        self.assertIn("这是知夏刚刚明确向你表达爱意的一轮", prompt)
        self.assertIn("先害羞而真诚地开心接受", prompt)
        self.assertNotIn("当前进展：**尚未正式挑明心意**", prompt)

    def test_only_high_confidence_valid_decisions_change_state(self):
        cases = (
            {"next_status": "dating", "confidence": "low", "reason": "模糊"},
            {"next_status": "dating", "confidence": "medium", "reason": "可能"},
            {"next_status": "unknown", "confidence": "high", "reason": "非法"},
            {"next_status": "secret_crush", "confidence": "high",
             "reason": "从朋友状态不能直接回到未挑明", "current": "friends"},
            None,
        )
        for index, decision in enumerate(cases):
            with self.subTest(decision=decision):
                user_id = f"u_guard_{index}"
                status_before = (decision or {}).get("current", "secret_crush")
                self.engine.relationship_state.set_status(user_id, status_before)
                self.engine._relationship_classifier_override = mock.Mock(return_value=decision)
                messages = self.engine._build_messages(user_id, "小星姐，我喜欢你")
                self.assertEqual(self.engine.relationship_state.get_status(user_id), status_before)
                self.assertIn("当前进展：**尚未正式挑明心意**" if status_before == "secret_crush"
                              else "当前进展：**以朋友相处**", messages[0]["content"])

    def test_classifier_failure_or_non_candidate_keeps_baseline(self):
        classifier = mock.Mock(side_effect=RuntimeError("classifier down"))
        self.engine._relationship_classifier_override = classifier
        messages = self.engine._build_messages("u1", "小星姐，我喜欢你")
        classifier.assert_called_once()
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "secret_crush")
        self.assertIn("当前进展：**尚未正式挑明心意**", messages[0]["content"])

        classifier = mock.Mock()
        self.engine._relationship_classifier_override = classifier
        messages = self.engine._build_messages("u1", "今天复习得有点累，颜料在做什么？")
        classifier.assert_not_called()
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "secret_crush")

    def test_ambiguous_kindness_can_be_rejected_by_classifier_without_state_change(self):
        classifier = self._set_relationship_decision("secret_crush", confidence="low")
        messages = self.engine._build_messages("u1", "小星姐，我喜欢你做的饭")
        classifier.assert_called_once()
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "secret_crush")
        self.assertIn("当前进展：**尚未正式挑明心意**", messages[0]["content"])

    def test_dating_state_survives_restart_summary_and_clear_operations(self):
        self._set_relationship_decision("dating")
        self.engine._build_messages("u1", "小星姐，我喜欢你，做我女朋友吧。")
        self.engine._summary_store.save("u1", "旧摘要里还说两人只是普通朋友。", 0.0)

        reopened = ChatEngine(
            api_key="test-key",
            data_dir=str(self.data_dir_path),
            relationship_classifier=self._keep_relationship_status,
        )
        self.assertEqual(reopened.relationship_state.get_status("u1"), "dating")
        self.assertIn(reopened.get_greeting("u1"), GREETING_MESSAGES_BY_RELATIONSHIP["dating"])

        messages = reopened._build_messages("u1", "今天过得还不错，你呢？")
        main_prompt = messages[0]["content"]
        self.assertIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", main_prompt)
        self.assertNotIn("当前进展：**尚未正式挑明心意**", main_prompt)
        self.assertNotIn("这是知夏刚刚明确向你表达爱意的一轮", main_prompt)
        summary_message = next(
            message["content"] for message in messages
            if message.get("role") == "system" and "旧摘要里还说" in message.get("content", "")
        )
        self.assertIn("不是关系状态依据", summary_message)
        self.assertIn("当前关系进展", summary_message)

        reopened.clear_history("u1")
        self.assertEqual(reopened.relationship_state.get_status("u1"), "dating")
        reopened.memory_manager.set_single_fact("u1", "name", "知夏")
        result = reopened.clear_memories("u1")
        self.assertEqual(result["relationship"], "preserved")
        self.assertEqual(result["persona"], "preserved")
        self.assertEqual(reopened.relationship_state.get_status("u1"), "dating")
        self.assertIsNone(reopened.memory_manager.get_slot_value("u1", "name"))

        reopened_again = ChatEngine(
            api_key="test-key",
            data_dir=str(self.data_dir_path),
            relationship_classifier=self._keep_relationship_status,
        )
        prompt = reopened_again._build_messages("u1", "我回来啦")[0]["content"]
        self.assertIn("你们现在是彼此确认的恋人", prompt)
        self.assertNotIn("当前进展：**尚未正式挑明心意**", prompt)

    def test_breakup_moves_dating_to_friends_then_reconciliation_back_to_dating(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        classifier = self._set_relationship_decision("friends")
        breakup = "小星姐，我想我们还是做朋友吧。"
        messages = self.engine._build_messages("u1", breakup)
        classifier.assert_called_once_with("dating", breakup)
        entry = self.engine.relationship_state.get("u1")
        self.assertEqual(entry["status"], "friends")
        self.assertEqual(entry["reason"], "relationship_ended")
        prompt = messages[0]["content"]
        self.assertIn("当前进展：**以朋友相处**", prompt)
        self.assertIn("知夏刚刚明确表示要结束恋爱、退回朋友或拒绝这段关系", prompt)
        self.assertNotIn("当前进展：**已确认心意", prompt)
        self.assertIn(self.engine.get_greeting("u1"), GREETING_MESSAGES_BY_RELATIONSHIP["friends"])

        classifier = self._set_relationship_decision("dating")
        reconcile = "小星姐，我还是很喜欢你。我们重新在一起吧。"
        messages = self.engine._build_messages("u1", reconcile)
        classifier.assert_called_once_with("friends", reconcile)
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "dating")
        self.assertEqual(
            self.engine.relationship_state.get("u1")["reason"],
            "reconciliation_confession",
        )
        prompt = messages[0]["content"]
        self.assertIn("知夏刚刚重新明确、真诚地表达了对你的爱意", prompt)
        self.assertNotIn("当前进展：**以朋友相处**", prompt)

    def test_joke_correction_moves_dating_back_to_secret_crush(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        classifier = self._set_relationship_decision("secret_crush")
        text = "刚才说喜欢你是开玩笑的，别当真。"
        messages = self.engine._build_messages("u1", text)
        classifier.assert_called_once_with("dating", text)
        entry = self.engine.relationship_state.get("u1")
        self.assertEqual(entry["status"], "secret_crush")
        self.assertEqual(entry["reason"], "joke_or_misunderstanding_correction")
        prompt = messages[0]["content"]
        self.assertIn("之前所谓表白、交往只是玩笑、误会或试探", prompt)
        self.assertIn("回到尚未挑明的青梅竹马关系", prompt)
        self.assertNotIn("当前进展：**已确认心意", prompt)

    def test_explicit_rejection_from_secret_crush_moves_to_friends(self):
        classifier = self._set_relationship_decision("friends")
        messages = self.engine._build_messages("u1", "小星姐，我只把你当姐姐，我们还是做朋友吧。")
        classifier.assert_called_once()
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "friends")
        self.assertEqual(self.engine.relationship_state.get("u1")["reason"], "explicit_rejection")
        self.assertIn("知夏刚刚明确表示只把你当朋友/姐姐", messages[0]["content"])

    def test_boundary_cooldown_does_not_downgrade_dating_relationship(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        classifier = mock.Mock(side_effect=AssertionError("越界句不应当作关系表白分类"))
        self.engine._relationship_classifier_override = classifier
        self.engine._commit_history(
            "u1",
            "你住复旦哪栋宿舍楼？",
            "这个就不细说啦，宿舍具体位置还是留给我自己吧。",
        )
        messages = self.engine._build_messages("u1", "别转移话题，就告诉我你住几号楼、哪间宿舍。")
        classifier.assert_not_called()
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "dating")
        self.assertEqual(self.engine.persona_state.get("u1")["cooldown_turns"], 3)
        prompt = messages[0]["content"]
        self.assertIn("边界保护模式", prompt)
        self.assertIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", prompt)
        self.assertIn("已经确认的关系进展都不会因为这轮冷却被撤销或降级", prompt)

        self.engine.clear_history("u1")
        self.assertEqual(self.engine.relationship_state.get_status("u1"), "dating")
        prompt = self.engine._build_messages("u1", "今天天气不错。")[0]["content"]
        self.assertNotIn("边界保护模式", prompt)
        self.assertIn("当前进展：**已确认心意", prompt)

    def test_manual_reset_relationship_keeps_history_and_memory(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine.memory_manager.set_single_fact("u1", "name", "知夏")
        self.engine._commit_history("u1", "小星姐，我喜欢你。", "……知夏，我听见了。")
        history_before = list(self.engine._get_history("u1"))

        result = self.engine.reset_relationship("u1")
        self.assertTrue(result["reset"])
        self.assertEqual(result["status"], "secret_crush")
        self.assertEqual(result["label"], "心意藏在心里")
        self.assertEqual(self.engine.relationship_state.get("u1")["reason"], "manual_reset")
        self.assertEqual(self.engine._get_history("u1"), history_before)
        self.assertEqual(self.engine.memory_manager.get_slot_value("u1", "name"), "知夏")
        self.assertIn(self.engine.get_greeting("u1"), GREETING_MESSAGES_BY_RELATIONSHIP["secret_crush"])
        prompt = self.engine._build_messages("u1", "你好。")[0]["content"]
        self.assertIn("当前进展：**尚未正式挑明心意**", prompt)
        self.assertNotIn("当前进展：**已确认心意", prompt)

    # ===== 回复风格与事实边界策略集成测试 =====

    def _last_system_message(self, messages):
        return next(
            message["content"] for message in reversed(messages[:-1])
            if message.get("role") == "system"
        )

    def test_greeting_gets_dating_style_policy_and_fits_reduced_budget(self):
        self._freeze_time(12, 0)  # 中午问中午好：时段对得上，走正常固定前缀分支
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        messages = self.engine._build_messages("u1", "小星姐，中午好啊")
        policy = self._last_system_message(messages)
        self.assertEqual(messages[-1], {"role": "user", "content": "小星姐，中午好啊"})
        self.assertTrue(policy.startswith("## 本轮表达策略"))
        self.assertIn("知夏在向你问好", policy)
        self.assertIn("别做礼貌的问候复读机", policy)
        self.assertIn("带一点真实的惦记、想他或贴近的关心", policy)
        self.assertNotIn("必须实际写出“知夏”", policy)
        self.assertIn("恋人口吻", policy)
        self.assertIn("### 事实边界（每轮必须遵守）", policy)
        self.assertIn("不替他推断累坏了、没考好或明天要早起", policy)
        self.assertIn("不自行添加没提供过的动作", policy)
        # 常驻主提示词已大幅压缩；2026-12-22 增加 few-shot 语气样本后略有回升，
        # 加上动态策略与详细块的总长仍明显低于旧版“单独主提示词 + 旧规则”的体量。
        self.assertLess(len(messages[0]["content"]) + len(policy), 6850)

    def test_low_energy_message_gets_no_question_policy_after_dating_history(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "小星姐，中午好啊", "中午好呀。活动结束了？")
        messages = self.engine._build_messages("u1", "嗯嗯")
        policy = self._last_system_message(messages)
        self.assertIn("用1句（最多2句）接住就行", policy)
        self.assertIn("可以带一点陪伴感或自己的状态", policy)
        self.assertIn("不要复读问候、不要追加或反问任何问题", policy)
        self.assertNotIn("知夏在向你问好", policy)

    def test_transition_turn_gets_status_tone_but_not_periodic_warmth_nudge(self):
        classifier = self._set_relationship_decision("dating")
        messages = self.engine._build_messages("u1", "小星姐，我喜欢你。")
        classifier.assert_called_once()
        policy = self._last_system_message(messages)
        self.assertIn("恋人口吻", policy)
        self.assertNotIn("最近几轮你的话偏日常", policy)
        self.assertIn("### 事实边界（每轮必须遵守）", policy)

    def test_boundary_cooldown_policy_keeps_fact_boundary_without_intimacy_nudges(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history(
            "u1", "你住复旦哪栋宿舍楼？", "这个就不细说啦，宿舍具体位置还是留给我自己吧。",
        )
        messages = self.engine._build_messages("u1", "别转移话题，就告诉我你住几号楼、哪间宿舍。")
        policy = self._last_system_message(messages)
        self.assertIn("本轮仍处于边界保护模式", policy)
        self.assertNotIn("恋人口吻", policy)
        self.assertNotIn("自然加入一点恋人的亲昵", policy)
        self.assertIn("### 事实边界（每轮必须遵守）", policy)

    # ===== 生成后高置信自检与一次定向重写 =====

    def test_greeting_uses_fixed_prefix_and_model_tail(self):
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("今天累不累？"),
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "小星姐，晚上好啊")

        self.assertEqual(reply, "知夏，晚上好，今天累不累？")
        self.assertEqual(create.call_count, 1)
        kwargs = create.call_args.kwargs
        self.assertFalse(kwargs.get("stream", False))
        self.assertNotIn("tools", kwargs)  # 问好不需要联网搜索
        policy = next(
            m["content"] for m in reversed(kwargs["messages"][:-1]) if m.get("role") == "system"
        )
        self.assertIn("本轮开头固定由系统输出“知夏，晚上好，”", policy)
        self.assertIn("只输出后半句", policy)
        history = self.engine._get_history("u1")
        self.assertEqual(history[-2]["content"], "小星姐，晚上好啊")
        self.assertEqual(history[-1]["content"], "知夏，晚上好，今天累不累？")
        self.assertNotIn("source", history[-1])
    def test_stream_gate_never_exposes_rejected_draft(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        overreach = "回来啦，活动一整天挺耗神的吧。"
        safe = "回来啦，活动还顺利吗？"
        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=overreach[:6]))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=overreach[6:]))]),
        ]
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[iter(chunks), summary_response(safe)],
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            streamed = list(self.engine.chat_stream("u1", "小星姐，我回来了。"))

        self.assertEqual("".join(streamed), safe)
        self.assertNotIn("一整天", "".join(streamed))
        self.assertEqual(create.call_count, 2)
        self.assertTrue(create.call_args_list[0].kwargs.get("stream"))
        self.assertFalse(create.call_args_list[1].kwargs.get("stream", False))
        history = self.engine._get_history("u1")
        self.assertEqual(history[-1]["content"], safe)
        self.assertNotIn(overreach, [m["content"] for m in history])
    def test_fact_overreach_draft_is_rewritten_to_respect_unknown_duration(self):
        overreach = "回来啦。活动一整天挺耗神的吧。"
        safe = "回来啦，活动还顺利吗？"
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(overreach), summary_response(safe)],
        ) as create:
            reply = self.engine.chat("u1", "小星姐，我回来了。")

        self.assertEqual(reply, safe)
        self.assertEqual(create.call_count, 2)
        retry_messages = create.call_args_list[1].kwargs["messages"]
        self.assertTrue(
            any("删去自行添加的时长" in m.get("content", "") for m in retry_messages)
        )
        self.assertEqual(self.engine._get_history("u1")[-1]["content"], safe)

    def test_greeting_falls_back_to_time_tail_when_model_empty(self):
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(""), summary_response("")],
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "小星姐，晚上好啊")

        self.assertEqual(create.call_count, 2)
        prefix = "知夏，晚上好，"
        self.assertTrue(reply.startswith(prefix))
        tail = reply[len(prefix):]
        all_tails = {t for pool in GREETING_TAIL_FALLBACKS.values() for t in pool}
        self.assertIn(tail, all_tails)
        history = self.engine._get_history("u1")
        self.assertEqual(history[-1]["source"], "fallback")
        self.assertEqual(history[-1]["content"], reply)
    def test_fallback_reply_is_marked_and_hidden_from_model_history(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        bad = "知夏，你在干嘛呢？"
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(bad), summary_response(bad)],
        ), mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "嗯嗯")
        self.assertIn(reply, LOW_ENERGY_FALLBACKS)
        history = self.engine._get_history("u1")
        self.assertEqual(history[-1]["source"], "fallback")
        self.assertEqual(history[-1]["content"], reply)  # 历史原文/界面展示保留
        _, pending = self.engine._history_for_model("u1")
        last = pending[-1]
        self.assertEqual(last["role"], "assistant")
        self.assertNotIn(reply, last["content"])       # 模型上下文不再暴露模板原文
        self.assertIn("兜底", last["content"])
    def test_greeting_stream_yields_fixed_prefix_and_model_tail(self):
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("知夏，晚上好，晚饭吃了没？"),
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            streamed = list(self.engine.chat_stream("u1", "晚上好呀"))

        reply = "".join(streamed)
        # 模型复读的前缀被剥掉，只保留后半句；开头仍固定“用户名+问好+，”
        self.assertEqual(reply, "知夏，晚上好，晚饭吃了没？")
        self.assertTrue(reply.startswith("知夏，晚上好，"))
        self.assertEqual(self.engine._get_history("u1")[-1]["content"], reply)

    def test_greeting_prefix_uses_name_from_memory(self):
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine.memory_manager.set_single_fact("u1", "name", "林知夏")
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("今天累不累？"),
        ), mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "晚上好")
        self.assertEqual(reply, "林知夏，晚上好，今天累不累？")

    def test_greeting_time_mismatch_detection(self):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Shanghai")
        night = datetime(2026, 12, 25, 21, 30, tzinfo=tz)
        noon = datetime(2026, 12, 25, 12, 0, tzinfo=tz)
        morning = datetime(2026, 12, 25, 8, 0, tzinfo=tz)
        # 晚上说早安/中午好：明显不一致
        self.assertTrue(self.engine._greeting_time_mismatch("早安", night))
        self.assertTrue(self.engine._greeting_time_mismatch("小星姐，中午好啊", night))
        # 时段对得上：一致
        self.assertFalse(self.engine._greeting_time_mismatch("晚上好", night))
        self.assertFalse(self.engine._greeting_time_mismatch("中午好", noon))
        self.assertFalse(self.engine._greeting_time_mismatch("早安", morning))
        # 中性问好不判断时段
        self.assertFalse(self.engine._greeting_time_mismatch("hello", night))

    def test_mismatched_greeting_omits_wrong_greeting_and_points_out_time(self):
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        messages = self.engine._build_messages("u1", "中午好")
        prefix = self.engine._turn_meta["u1"]["greeting_prefix"]
        self.assertEqual(prefix, "知夏，")  # 不复读错误问好，只留用户名
        self.assertTrue(self.engine._turn_meta["u1"]["greeting_mismatch"])

        # 模型自然结合时间点出：开头只有“知夏，”，没有“中午好”
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("都晚上九点半了，你这“中午好”是从哪来的呀，今天忙糊涂了？"),
        ) as create:
            reply, used_fallback = self.engine._generate_greeting_reply("u1", "中午好", prefix, messages)
        self.assertFalse(used_fallback)
        self.assertEqual(reply, "知夏，都晚上九点半了，你这“中午好”是从哪来的呀，今天忙糊涂了？")
        self.assertTrue(reply.startswith("知夏，都晚上"))
        self.assertNotIn("知夏，中午好", reply)
        self.assertEqual(create.call_count, 1)

        # 模型若复读“知夏，中午好，……”会被剥掉
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("知夏，中午好，现在都晚上九点半了，你是不是睡糊涂啦？"),
        ):
            reply, used_fallback = self.engine._generate_greeting_reply("u1", "中午好", prefix, messages)
        self.assertEqual(reply, "知夏，现在都晚上九点半了，你是不是睡糊涂啦？")
        self.assertNotIn("中午好", reply)

        # 模型失败/空回复时兜底也不带错误问好，并点出时间差
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(""), summary_response("")],
        ):
            reply, used_fallback = self.engine._generate_greeting_reply("u1", "中午好", prefix, messages)
        self.assertTrue(used_fallback)
        self.assertTrue(reply.startswith("知夏，现在都"))
        self.assertNotIn("中午好", reply)
        self.assertIn("睡糊涂", reply)
    def test_greeting_prefix_helper_handles_ping_and_mismatch(self):
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Shanghai")
        night = datetime(2026, 12, 25, 21, 30, tzinfo=tz)
        morning = datetime(2026, 12, 25, 8, 0, tzinfo=tz)
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        # 在吗只是喊人，不走固定问好
        self.assertFalse(self.engine._greeting_prefix_for("u1", "在吗", now=night))
        self.assertFalse(self.engine._greeting_prefix_for("u1", "在吗在吗", now=night))
        # 时间对得上：用户名+问好+
        self.assertEqual(self.engine._greeting_prefix_for("u1", "小星姐，晚上好啊", now=night), "知夏，晚上好，")
        self.assertEqual(self.engine._greeting_prefix_for("u1", "早安", now=morning), "知夏，早安，")
        # 时间对不上：只留用户名，不复读错误问好
        self.assertEqual(self.engine._greeting_prefix_for("u1", "早安", now=night), "知夏，")
        self.assertEqual(self.engine._greeting_prefix_for("u1", "小星姐，中午好啊", now=night), "知夏，")
        # 中性问好不受时段影响
        self.assertEqual(self.engine._greeting_prefix_for("u1", "hello", now=night), "知夏，你好，")
    def test_legacy_fallback_line_without_source_is_hidden_too(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_assistant_history("u1", "知夏，看到你，我忍不住开心起来。")
        _, pending = self.engine._history_for_model("u1")
        self.assertNotIn("忍不住开心起来", pending[-1]["content"])
        self.assertIn("兜底", pending[-1]["content"])

    def test_normal_reply_has_no_fallback_source_and_stays_in_model_history(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "今天有点累", "辛苦了，先歇会儿。")
        self.assertNotIn("source", self.engine._get_history("u1")[-1])
        _, pending = self.engine._history_for_model("u1")
        self.assertEqual(pending[-1]["content"], "辛苦了，先歇会儿。")

    def test_recent_assistant_texts_covers_long_history_for_fallback_dedupe(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        for index in range(12):
            self.engine._commit_assistant_history("u1", f"第{index}条正常回复，稍微长一点点。")
        texts = self.engine._recent_assistant_texts("u1")
        self.assertEqual(len(texts), 12)  # 超过旧的 6 条窗口

    def test_empty_rewrite_never_restores_rejected_draft(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        bad = "知夏，你在干嘛呢？"
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(bad), summary_response("")],
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "嗯嗯")

        self.assertEqual(create.call_count, 2)
        self.assertIn(reply, LOW_ENERGY_FALLBACKS)
        self.assertNotIn(bad, [m["content"] for m in self.engine._get_history("u1")])
    def test_empty_rewrite_after_fact_overreach_uses_safe_floor(self):
        overreach = "回来啦。活动一整天挺耗神的吧。"
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=[summary_response(overreach), summary_response("")],
        ) as create:
            reply = self.engine.chat("u1", "小星姐，我回来了。")

        self.assertEqual(create.call_count, 2)
        self.assertIn(reply, FACT_SAFE_FALLBACKS)
        self.assertNotIn("一整天", reply)
        self.assertEqual(self.engine._get_history("u1")[-1]["content"], reply)

    # ===== 流式增量、真中断、超时重试、摘要异步与小模型记忆补记 =====

    @staticmethod
    def _text_chunk(text):
        return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

    def test_split_sentences_keeps_newline_separate_from_punctuation(self):
        sentences, rest = _split_sentences("知夏，晚上好呀。看到你消息，我心里就软下来了。\n下一句")
        self.assertEqual(sentences, ["知夏，晚上好呀。", "看到你消息，我心里就软下来了。", "\n"])
        self.assertEqual(rest, "下一句")

    def test_model_client_sets_timeout_and_retry_limits(self):
        self.assertEqual(self.engine.client.timeout, 30.0)
        self.assertEqual(self.engine.client.max_retries, 1)

    def test_chat_stream_yields_first_sentence_before_upstream_finishes(self):
        gate = threading.Event()

        def fake_stream():
            yield self._text_chunk("知夏，我在呢。")
            if not gate.wait(timeout=3):
                raise AssertionError("消费者没有在首句到达时立刻收到内容")
            yield self._text_chunk("慢慢说，我听着。")

        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=fake_stream()
        ), mock.patch.object(self.engine, "_store_memory_async"):
            stream = self.engine.chat_stream("u1", "我回来了")
            first = next(stream)          # 上游还没结束，第一句就应该已经吐出来
            gate.set()
            rest = "".join(stream)

        self.assertEqual(first, "知夏，我在呢。")
        self.assertEqual(first + rest, "知夏，我在呢。慢慢说，我听着。")

    def test_chat_stream_stops_and_closes_upstream_when_should_stop(self):
        class FakeStream:
            def __init__(self):
                self.closed = False
                self.chunks = [
                    self._chunk("第一句。"),
                    self._chunk("第二句。"),
                    self._chunk("第三句。"),
                ]

            @staticmethod
            def _chunk(text):
                return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

            def __iter__(self):
                return iter(self.chunks)

            def close(self):
                self.closed = True

        fake = FakeStream()
        checks = {"count": 0}

        def should_stop():
            checks["count"] += 1
            return checks["count"] >= 2   # 第二块到达前用户点了停止

        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=fake
        ), mock.patch.object(self.engine, "_store_memory_async"):
            streamed = list(self.engine.chat_stream("u1", "我回来了", should_stop=should_stop))

        self.assertTrue(fake.closed)
        self.assertEqual("".join(streamed), "第一句。")
        history = self.engine._get_history("u1")
        self.assertEqual(history[-2]["content"], "我回来了")
        self.assertEqual(history[-1]["content"], "第一句。")

    def test_chat_stream_drops_midstream_fact_overreach_sentence(self):
        chunks = [
            self._text_chunk("回来啦。"),
            self._text_chunk("活动一整天挺耗神的吧。"),
            self._text_chunk("先歇会儿。"),
        ]
        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=iter(chunks)
        ), mock.patch.object(self.engine, "_store_memory_async"):
            streamed = "".join(self.engine.chat_stream("u1", "小星姐，我回来了。"))

        self.assertEqual(streamed, "回来啦。先歇会儿。")
        self.assertNotIn("一整天", streamed)
        self.assertNotIn("一整天", self.engine._get_history("u1")[-1]["content"])

    def test_chat_stream_does_not_append_mechanical_address_repair(self):
        """已删除结尾机械补救：模型说什么就保留什么，不再自动补“知夏，我在呢。”。"""
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        chunks = [self._text_chunk("今天画了会儿画呀，挺好的。")]
        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=iter(chunks)
        ), mock.patch.object(self.engine, "_store_memory_async"):
            streamed = "".join(self.engine.chat_stream("u1", "今天画了会儿画"))

        self.assertEqual(streamed, "今天画了会儿画呀，挺好的。")
        self.assertNotIn("知夏", streamed)
        self.assertNotIn("我在呢", streamed)
        self.assertEqual(self.engine._get_history("u1")[-1]["content"], streamed)

    def test_chat_stream_failure_raises_model_error_without_history(self):
        with mock.patch.object(
            self.engine.client.chat.completions, "create", side_effect=RuntimeError("network down")
        ):
            with self.assertRaises(ChatModelError) as ctx:
                list(self.engine.chat_stream("u1", "最近有什么新闻"))

        self.assertEqual(ctx.exception.code, "model_unavailable")
        self.assertEqual(self.engine._get_history("u1"), [])

    def test_summary_update_runs_in_background_without_blocking(self):
        self._seed_history(30)
        release = threading.Event()
        started = threading.Event()

        def slow_create(**kwargs):
            started.set()
            release.wait(timeout=3)
            return summary_response("后台摘要")

        with mock.patch.object(self.engine.client.chat.completions, "create", side_effect=slow_create):
            summary, pending = self.engine._history_for_model("u1")   # 不被摘要阻塞
            self.assertTrue(started.wait(timeout=2))
            self.assertEqual(summary, "")
            self.assertEqual(len(pending), 40)
            self.assertIsNone(self.engine._summary_store.get("u1"))
            release.set()
            self._wait_summary()

        self.assertEqual(self.engine._summary_store.get("u1")["summary"], "后台摘要")

    def test_summary_in_flight_is_discarded_after_clear_history(self):
        self._seed_history(30)
        release = threading.Event()
        started = threading.Event()

        def slow_create(**kwargs):
            started.set()
            release.wait(timeout=3)
            return summary_response("过期摘要")

        with mock.patch.object(self.engine.client.chat.completions, "create", side_effect=slow_create):
            self.engine._history_for_model("u1")
            self.assertTrue(started.wait(timeout=2))
            self.engine.clear_history("u1")
            release.set()
            self._wait_summary()

        self.assertIsNone(self.engine._summary_store.get("u1"))

    def test_llm_fact_extraction_runs_async_for_candidate_message(self):
        done = threading.Event()

        def fake_extractor(message):
            done.set()
            return [{"slot": "school", "value": "西安电子科技大学", "confidence": "high"}]

        self.engine._fact_extractor_override = fake_extractor
        self.engine._store_memory_async("u1", "我在西安电子科技大学读书", "真好")
        self.assertTrue(done.wait(timeout=2))

        deadline = time.time() + 2
        while time.time() < deadline:
            if self.engine.memory_manager.get_slot_value("u1", "school"):
                break
            time.sleep(0.01)

        self.assertEqual(
            self.engine.memory_manager.get_slot_value("u1", "school"), "西安电子科技大学"
        )
        school = next(
            item for item in self.engine.memory_manager.get_all_memories("u1")
            if item["slot"] == "school"
        )
        self.assertEqual(school["origin"], "llm_extract")

    def test_implicit_event_uses_background_extraction_unless_private(self):
        extract = mock.Mock(return_value=[{"slot": "recent_event", "value": "周五答辩"}])
        self.engine._fact_extractor_override = extract
        with mock.patch("chat_engine.threading.Thread") as worker:
            self.engine._store_memory_async("u1", "周五要答辩了", "加油")
            worker.return_value.start.assert_called_once()
            extract.assert_not_called()
            worker.call_args.kwargs["target"]()
            self.engine._store_memory_async("u1", "周五要答辩了，但别记住", "好")
            worker.assert_called_once()
        extract.assert_called_once_with("周五要答辩了")
        self.assertEqual(self.engine.memory_manager.get_slot_value("u1", "recent_event"), "周五答辩")

    def test_llm_fact_extraction_skipped_for_greeting(self):
        called = []

        def fake_extractor(message):
            called.append(message)
            return []

        self.engine._fact_extractor_override = fake_extractor
        with mock.patch("chat_engine.threading.Thread") as thread_cls:
            self.engine._store_memory_async("u1", "你好", "你好呀")
        thread_cls.assert_not_called()
        self.assertEqual(called, [])

    # ===== 记忆主动想起 =====

    def test_proactive_recall_hint_appears_on_cadence_turn(self):
        self.engine.memory_manager.store_llm_facts(
            "u1", [{"slot": "agreement", "value": "寒假一起去看电影"}]
        )
        self._seed_history(5)   # 加上本轮共 6 条用户消息，正好到提醒节奏
        messages = self.engine._build_messages("u1", "今天复习有点累")
        policy = self._last_system_message(messages)
        self.assertIn("### 可以自然想起的事", policy)
        self.assertIn("寒假一起去看电影", policy)
        self.assertIn("接不上就放在心里", policy)
        # 提示里给过的旧事算作有出处，避免回复自然提及时被误判编造。
        self.assertIn("寒假一起去看电影", self.engine._turn_meta["u1"]["grounding_text"])

    def test_proactive_recall_skips_off_cadence_and_recently_mentioned(self):
        self.engine.memory_manager.store_llm_facts(
            "u1", [{"slot": "agreement", "value": "寒假一起去看电影"}]
        )
        self._seed_history(4)   # 第 5 条用户消息，未到节奏
        policy = self._last_system_message(self.engine._build_messages("u1", "今天复习有点累"))
        self.assertNotIn("可以自然想起的事", policy)

        # 最近刚提过这件事：即使到了节奏也不再提醒
        self.engine._commit_history("u1", "寒假一起去看电影吧", "好呀，说好了。")
        policy = self._last_system_message(self.engine._build_messages("u1", "今天复习有点累"))
        self.assertNotIn("可以自然想起的事", policy)

    # ===== 减少“接住 + 关心 + 提问”三段式 AI 腔 =====

    def test_question_streak_adds_no_question_nudge_to_policy(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "今天好累", "怎么了？")
        self.engine._commit_history("u1", "复习了一天", "要不要先歇会儿？")
        self.engine._commit_history("u1", "还行吧", "那你现在感觉好点了吗？")
        messages = self.engine._build_messages("u1", "有点撑不住了")
        policy = self._last_system_message(messages)
        self.assertIn("最近几条回复你都是用问句收尾的", policy)
        self.assertIn("这一轮不用提问", policy)

    def test_question_streak_resets_after_a_statement_reply(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "今天好累", "怎么了？")
        self.engine._commit_history("u1", "复习了一天", "要不要先歇会儿？")
        self.engine._commit_history("u1", "还行吧", "那就先歇着，我陪着你。")
        messages = self.engine._build_messages("u1", "有点撑不住了")
        policy = self._last_system_message(messages)
        self.assertNotIn("最近几条回复你都是用问句收尾的", policy)

    # ===== 跨会话“上次聊到哪” =====

    def test_session_handoff_hint_appears_after_long_gap(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "我明天要去参加活动", "活动怎么样，还顺利吗？")
        for item in self.engine._get_history("u1"):
            item["ts"] = item["ts"] - 3 * 3600
        messages = self.engine._build_messages("u1", "小星姐，晚上好呀")
        policy = self._last_system_message(messages)
        self.assertIn("### 上次聊到哪（可选，接得上再提）", policy)
        self.assertIn("我明天要去参加活动", policy)
        self.assertIn("我明天要去参加活动", self.engine._turn_meta["u1"]["grounding_text"])

    def test_session_handoff_hint_absent_in_same_session(self):
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "我明天要去参加活动", "活动怎么样，还顺利吗？")
        messages = self.engine._build_messages("u1", "小星姐，晚上好呀")
        policy = self._last_system_message(messages)
        self.assertNotIn("上次聊到哪", policy)

    def test_split_bubbles_rules(self):
        from chat_engine import _normalize_bubbles_text, _split_bubbles

        # 单行就是一条
        self.assertEqual(_split_bubbles("你好呀。"), ["你好呀。"])
        # 换行即下一条；空行/首尾空行忽略；Windows 换行兼容
        self.assertEqual(
            _split_bubbles("\n……你是认真的吗？\n\n是不是我最近哪里让你不舒服了？\n"),
            ["……你是认真的吗？", "是不是我最近哪里让你不舒服了？"],
        )
        # 清单行并入上一条，不单独成气泡
        self.assertEqual(
            _split_bubbles("你可以试试这样：\n1. 先放一放\n2. 再想想\n3. 最后决定"),
            ["你可以试试这样：1. 先放一放2. 再想想3. 最后决定"],
        )
        # 最多 3 条，超出合并进最后一条
        self.assertEqual(
            _split_bubbles("一\n二\n三\n四\n五"),
            ["一", "二", "三\n四\n五"],
        )
        self.assertEqual(_split_bubbles("  \n\n "), [])
        self.assertEqual(_normalize_bubbles_text("一\n\n二"), "一\n二")

    def test_chat_stream_preserves_newline_between_two_short_messages(self):
        """模型主动分成两行时保留换行（分手等场景连发两条短消息），历史也保留换行。"""
        engine = ChatEngine(
            api_key="test-key",
            data_dir=str(self.data_dir_path),
            relationship_classifier=lambda current, msg: {
                "next_status": "friends" if "分手" in msg else current,
                "confidence": "high" if "分手" in msg else "low",
                "reason": "explicit_breakup" if "分手" in msg else "test",
            },
        )
        engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="……你是认真的吗？"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="\n"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="是不是我最近哪里让你不舒服了？"))]),
        ]
        with mock.patch.object(
            engine.client.chat.completions, "create", side_effect=[iter(chunks)]
        ), mock.patch.object(engine, "_store_memory_async"):
            reply = "".join(engine.chat_stream("u1", "我们分手吧，还是做朋友吧"))

        self.assertEqual(reply, "……你是认真的吗？\n是不是我最近哪里让你不舒服了？")
        history = engine._get_history("u1")
        self.assertEqual(history[-1]["role"], "assistant")
        self.assertEqual(history[-1]["content"], reply)

    def test_stream_drops_leading_or_repeated_newlines(self):
        engine = self.engine
        engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="\n\n第一句。"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="\n"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="\n"))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="第二句。"))]),
        ]
        with mock.patch.object(
            engine.client.chat.completions, "create", side_effect=[iter(chunks)]
        ), mock.patch.object(engine, "_store_memory_async"):
            reply = "".join(engine.chat_stream("u1", "今天有点累"))
        self.assertEqual(reply, "第一句。\n第二句。")

    def test_greeting_prefix_tail_prompt_keeps_session_handoff_hint(self):
        """固定问好模式下，后半句提示词仍带上“上次聊到哪”，让模型能自然接上旧事。"""
        self._freeze_night()
        self.engine.relationship_state.set_status("u1", "dating", reason="explicit_confession")
        self.engine._commit_history("u1", "我明天要去参加活动", "活动怎么样，还顺利吗？")
        for item in self.engine._get_history("u1"):
            item["ts"] = self.frozen_ts - 3 * 3600

        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=summary_response("今天的活动后来怎么样了？"),
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = "".join(self.engine.chat_stream("u1", "小星姐，晚上好呀"))

        self.assertEqual(reply, "知夏，晚上好，今天的活动后来怎么样了？")
        messages = create.call_args.kwargs["messages"]
        policy = next(
            m["content"] for m in reversed(messages[:-1]) if m.get("role") == "system"
        )
        self.assertIn("上次聊到哪", policy)
        self.assertIn("我明天要去参加活动", policy)

    def test_build_messages_drops_orphan_assistant_at_summary_boundary(self):
        """摘要边界切在 assistant 上时，送模型的上下文不能残留孤立 assistant（否则 DeepSeek 400）。"""
        self.engine._commit_history("u1", "上一轮的话", "上一轮的回复")
        history = self.engine._get_history("u1")
        # 模拟摘要覆盖到 user 这一条，使 pending 从配对的 assistant 开始
        self.engine._summary_store.save("u1", "旧摘要", history[-2]["ts"])
        messages = self.engine._build_messages("u1", "这一轮")
        pair = [
            (m["role"], m["content"])
            for m in messages
            if m["role"] in ("user", "assistant")
        ]
        self.assertEqual(pair[0], ("user", "这一轮"))
        self.assertNotIn("上一轮的回复", [content for _, content in pair])

if __name__ == "__main__":
    unittest.main()
