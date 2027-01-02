import os
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from proactive_service import (  # noqa: E402
    ProactiveService,
    daily_window_for,
)
from settings_store import SettingsStore  # noqa: E402

SHANGHAI_TZ = datetime.now().astimezone().tzinfo


def _sh_dt(day=23, hour=12, minute=0):
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai"))


class _FakeMemory:
    def __init__(self):
        self.items = []

    def add(self, fact_id, memory, slot, recorded_at):
        stamp = datetime.fromisoformat(recorded_at).timestamp()
        self.items.append({
            "id": fact_id, "memory": memory, "slot": slot, "recorded_at": recorded_at,
            "event": dict(window=[stamp, stamp+3600], status="open", kind=slot,
                          revision=0, valid_until=stamp+9*86400),
        })

    def mark_followed(self, *args):
        pass

    def get_all_memories(self, user_id):
        return list(self.items)


class _FakeEngine:
    def __init__(self, data_dir, enabled=True):
        self._data_dir = data_dir
        self.histories = {"u1": []}
        self.memory_manager = _FakeMemory()
        self._settings = {"proactive_enabled": enabled}
        self.generated = []
        self.delivery_lock = threading.RLock()
        self.generate_result = {"message": "突然想起你说的面试，后来怎么样啦？"}

    def get_settings(self, user_id):
        return dict(self._settings)

    def _get_history(self, user_id):
        return list(self.histories.get(user_id, []))

    def get_emotion(self, user_id):
        return {"mood": "gentle"}

    def delivery_state(self, user_id):
        return {}

    def chat_in_progress(self, user_id):
        return False

    def pending_topics(self, user_id):
        from response_policy import paused_topics
        return paused_topics(self._get_history(user_id))

    def delivery_token(self, user_id):
        return len(self._get_history(user_id))

    def _commit_assistant_history(self, user_id, text, **kwargs):
        return True

    def generate_proactive_message(self, user_id, kind, detail="", window="", **kwargs):
        self.generated.append({"kind": kind, "detail": detail, "window": window})
        if self.generate_result is None:
            return {"message": "", "emotion": self.get_emotion(user_id)}
        return {
            "message": self.generate_result["message"],
            "kind": kind,
            "emotion": self.get_emotion(user_id),
        }


class ProactivePlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xiaoxing-proactive-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.engine = _FakeEngine(self.tmp)
        self.service = ProactiveService(self.engine)

    def _daily_window_time(self, user_id="u1", date_text="2026-12-23"):
        window = daily_window_for(user_id, date_text)
        return window, (_sh_dt(23, 9, 0) if window == "morning" else _sh_dt(23, 21, 0))

    def test_disabled_returns_none(self):
        self.engine._settings["proactive_enabled"] = False
        self.assertIsNone(self.service.plan("u1", now=_sh_dt(23, 9, 0)))
        self.assertIsNone(self.service.plan("u1", now=_sh_dt(23, 21, 0)))

    def test_quiet_hours_and_outside_allowed_window(self):
        for hour, minute in ((23, 30), (7, 0), (22, 45)):
            with self.subTest(hour=hour):
                self.assertIsNone(self.service.plan("u1", now=_sh_dt(23, hour, minute)))

    def test_daily_greeting_only_in_deterministic_window(self):
        window, due_time = self._daily_window_time()
        other_time = _sh_dt(23, 21, 0) if window == "morning" else _sh_dt(23, 9, 0)
        plan = self.service.plan("u1", now=due_time)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["kind"], "daily")
        self.assertEqual(plan["window"], window)
        # 另一时段不会重复发；中午也不发
        self.assertIsNone(self.service.plan("u1", now=other_time))
        self.assertIsNone(self.service.plan("u1", now=_sh_dt(23, 12, 0)))

    def test_recent_conversation_blocks_daily_greeting(self):
        _, due_time = self._daily_window_time()
        recent_ts = (due_time - timedelta(hours=2)).timestamp()
        self.engine.histories["u1"] = [{"role": "user", "content": "在吗", "ts": recent_ts}]
        self.assertIsNone(self.service.plan("u1", now=due_time))

        old_ts = (due_time - timedelta(hours=5)).timestamp()
        self.engine.histories["u1"] = [{"role": "user", "content": "在吗", "ts": old_ts}]
        plan = self.service.plan("u1", now=due_time)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["kind"], "daily")

    def test_followup_selected_and_marked_once(self):
        now = _sh_dt(23, 15, 0)
        recorded = (now - timedelta(hours=20)).isoformat()
        self.engine.memory_manager.add("f1", "近期事件：昨晚面试", "recent_event", recorded)
        self.engine.histories["u1"] = [
            {"role": "user", "content": "今天有点累", "ts": (now - timedelta(hours=2)).timestamp()},
        ]
        plan = self.service.plan("u1", now=now)
        self.assertEqual(plan["kind"], "followup")
        self.assertEqual(plan["fact_id"], "f1")
        self.assertIn("面试", plan["memory"])

        result = self.service.poll("u1", now=now)
        self.assertEqual(result["message"], "突然想起你说的面试，后来怎么样啦？")
        self.assertEqual(result["reason"], "followup")
        self.assertEqual(self.engine.generated[-1]["kind"], "followup")

        # 同一天不会再次主动发
        self.assertIsNone(self.service.plan("u1", now=now))
        # 状态落盘：新实例仍记得今天已发过、f1 已跟进过
        reloaded = ProactiveService(self.engine)
        self.assertIsNone(reloaded.plan("u1", now=now))
        self.assertIn("f1", reloaded._user_state("u1").get("followed_up", []))

    def test_followup_skips_too_new_too_old_or_recently_mentioned(self):
        now = _sh_dt(23, 15, 0)
        # 太新（5 小时）
        self.engine.memory_manager.add("new", "近期事件：今晚有课", "recent_event", (now - timedelta(hours=5)).isoformat())
        # 太旧（8 天）
        self.engine.memory_manager.add("old", "约定：寒假看电影", "agreement", (now - timedelta(days=8)).isoformat())
        # 最近对话里刚提过
        self.engine.memory_manager.add("mentioned", "约定：一起去看电影", "agreement", (now - timedelta(hours=20)).isoformat())
        self.engine.histories["u1"] = [
            {"role": "assistant", "content": "一起去看电影呀", "ts": (now - timedelta(hours=2)).timestamp()},
        ]
        self.assertIsNone(self.service.plan("u1", now=now))

    def test_poll_returns_null_when_generation_empty(self):
        _, due_time = self._daily_window_time()
        self.engine.generate_result = None
        result = self.service.poll("u1", now=due_time)
        self.assertIsNone(result["message"])
        self.assertIsNone(result["reason"])
        # 没发出去就不算今天已发
        self.assertIsNone(self.service._user_state("u1").get("last_sent_date"))
        self.engine.generate_result = {"message": "早呀。"}
        self.assertEqual(self.service.poll("u1", now=due_time)["message"], "早呀。")

    def test_disabled_setting_is_respected_from_engine(self):
        _, due_time = self._daily_window_time()
        self.engine._settings["proactive_enabled"] = False
        self.assertIsNone(self.service.plan("u1", now=due_time))


class ProactiveGenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="xiaoxing-proactive-engine-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        from chat_engine import ChatEngine
        self.engine = ChatEngine(
            api_key="test-key",
            data_dir=self.tmp,
            relationship_classifier=lambda current, _msg: {
                "next_status": current, "confidence": "low", "reason": "test",
            },
        )

    @staticmethod
    def _response(text):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])

    def test_generate_cleans_text_and_commits_assistant_only(self):
        raw = '  “知夏，明天面试吧？”\n东西都准备好了没，别熬太晚。\n'
        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=self._response(raw)
        ) as create:
            result = self.engine.generate_proactive_message(
                "u1", "followup", detail="近期事件：明天面试"
            )
        self.assertEqual(result["message"], "知夏，明天面试吧？\n东西都准备好了没，别熬太晚。")
        self.assertEqual(result["kind"], "followup")
        history = self.engine._get_history("u1")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["role"], "assistant")
        self.assertEqual(history[0]["content"], result["message"])
        kwargs = create.call_args.kwargs
        self.assertTrue(all(m["role"] == "system" for m in kwargs["messages"]))
        instruction = kwargs["messages"][-1]["content"]
        self.assertIn("主动", instruction)
        self.assertIn("明天面试", instruction)
        self.assertIn("想分两句说时直接换行", instruction)

    def test_generate_proactive_normalizes_bubbles(self):
        from chat_engine import _split_bubbles

        # 空行忽略、最多 3 条（第四条并入第三条）
        raw = "早呀。\n\n今天也慢慢来，\n别急。\n第三句。\n第四句。"
        with mock.patch.object(
            self.engine.client.chat.completions, "create", return_value=self._response(raw)
        ):
            result = self.engine.generate_proactive_message("u1", "daily", window="morning")
        self.assertEqual(result["message"], "早呀。\n今天也慢慢来，\n别急。\n第三句。\n第四句。")
        # 按行拆：空行被去掉；最多 3 个气泡，后面并入第三条
        parts = _split_bubbles(result["message"])
        self.assertEqual(len(parts), 3)
        self.assertEqual(parts[0], "早呀。")
        self.assertEqual(parts[1], "今天也慢慢来，")
        self.assertEqual(parts[2], "别急。\n第三句。\n第四句。")

    def test_generate_stays_silent_on_forbidden_or_empty(self):
        for raw in ("作为AI我不能主动发消息", "   "):
            with self.subTest(raw=raw):
                engine = self.engine
                engine.histories.pop("u1", None)
                with mock.patch.object(
                    engine.client.chat.completions, "create", return_value=self._response(raw)
                ):
                    result = engine.generate_proactive_message("u1", "followup", detail="约定：寒假看电影")
                self.assertFalse(result["message"])
                self.assertEqual(engine._get_history("u1"), [])

    def test_generate_stays_silent_on_api_error(self):
        with mock.patch.object(
            self.engine.client.chat.completions,
            "create",
            side_effect=RuntimeError("network down"),
        ):
            result = self.engine.generate_proactive_message("u1", "daily", window="morning")
        self.assertFalse(result["message"])
        self.assertEqual(self.engine._get_history("u1"), [])


class ProactiveSettingsTests(unittest.TestCase):
    def test_default_enabled_and_toggle(self):
        tmp = tempfile.mkdtemp(prefix="xiaoxing-proactive-settings-")
        self.addCleanup(shutil.rmtree, tmp, True)
        store = SettingsStore(data_dir=tmp)
        self.assertTrue(store.get("u1")["proactive_enabled"])
        updated = store.update("u1", {"proactive_enabled": False})
        self.assertFalse(updated["proactive_enabled"])
        with self.assertRaises(ValueError):
            store.update("u1", {"proactive_enabled": "no"})


if __name__ == "__main__":
    unittest.main()
