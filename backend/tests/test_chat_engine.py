import os
import shutil
import sys
import tempfile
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
    _authoritative_time_text,
    _chinese_colloquial_time,
    _extract_city_reply,
    _is_pure_local_time_question,
    _SUMMARY_SYSTEM_PROMPT,
    _LEGACY_PERSONA_CUTOFF_TS,
    _FIXED_PERSONA_CUTOFF_TS,
)
from persona import build_system_prompt, GREETING_MESSAGES, SHANGHAI_TZ
from summary_store import SummaryStore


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
        self.engine = ChatEngine(api_key="test-key", data_dir=str(self.data_dir_path))

    def _seed_history(self, pairs, start_pair=0):
        for i in range(pairs):
            n = start_pair + i
            self.engine._commit_history("u1", f"用户消息{2 * n}", f"回复{2 * n + 1}")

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
        self.assertIn("在理解用户消息时", prompt)
        self.assertIn("现在在上海市的复旦大学艺术设计系读大四", prompt)
        self.assertIn("出生和成长地是河北省雄安新区", prompt)
        self.assertNotIn("小星没有现实中的固定城市和住址", prompt)
        self.assertIn("只有在需要外部实时事实", prompt)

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
        self.assertIn("只有对话中明确发生的亲昵表达、表白或双方确认", _SUMMARY_SYSTEM_PROMPT)
        self.assertIn("过时人设说法，直接删去", _SUMMARY_SYSTEM_PROMPT)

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
            choices=[SimpleNamespace(message=SimpleNamespace(content="你好呀"))]
        )
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            return_value=fake_response,
        ) as create, mock.patch.object(self.engine, "_store_memory_async"):
            reply = self.engine.chat("u1", "你好")

        self.assertEqual(reply, "你好呀")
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
        self.assertEqual(reply, "我不太清楚")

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
            reply = "".join(self.engine.chat_stream("u1", "你好"))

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
            self._seed_history(10, start_pair=30)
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
            self._seed_history(10, start_pair=30)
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
        self.assertIn("你们是同一个小村子里的青梅竹马", prompt)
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
        self.assertIn("复旦大学艺术设计系大四", prompt)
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
        self.assertIn("复旦大学艺术设计系大四", system_prompt)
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


if __name__ == "__main__":
    unittest.main()
