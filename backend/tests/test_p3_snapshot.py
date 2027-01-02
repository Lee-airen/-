"""Offline tests for one logical turn across policy, transport and persistence."""
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import Clock, USER, isolated_clock, make_engine
from chat_engine import ChatModelError, TurnUnavailable


class TurnSnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.clock = Clock()
        scope = isolated_clock(self.clock)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.e = make_engine(self.root, False, confirmed=True)
        self.addCleanup(self.e.client.close)

    def files(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.glob("*.json")}

    def fail_stream(self, text, *, turn_id="first", retry=False):
        with patch.object(self.e.client.chat.completions, "create", side_effect=TimeoutError):
            with self.assertRaises(ChatModelError):
                list(self.e.chat_stream(USER, text, turn_id=turn_id, retry=retry))

    def test_two_policies_share_evidence_without_mutation_even_across_midnight(self):
        e = self.e
        e._commit_history(USER, "我喜欢滑雪", "记住了")
        e._store_memory_sync(USER, "我喜欢滑雪", "好")
        snap = e._prepare_turn(USER, "我喜欢什么？")
        before = self.files()
        with self.assertRaises(FrozenInstanceError):
            snap.message = "篡改"
        normal, meta = e._assemble_messages(snap)
        self.clock.at += timedelta(days=1)

        def alternate(text, **context):
            context["history"].clear()
            return "仅用于离线对照的表达策略"

        other, other_meta = e._assemble_messages(snap, policy=alternate)
        self.assertNotEqual(normal, other)
        self.assertIn("仅用于离线对照", str(other))
        self.assertIn("滑雪", str(other))
        self.assertEqual(meta, other_meta)
        other[0]["content"] = "改动副本"
        other_meta["memory_context"]["selected"].clear()
        self.assertEqual((normal, meta), e._assemble_messages(snap))
        self.assertEqual(before, self.files())
        self.assertNotIn(USER, e._turn_meta)
        self.assertEqual([], e.calls)

    def test_failed_stream_then_normal_retry_only_applies_relationship_once(self):
        e = self.e
        text = "小星姐，我喜欢你，我想和你在一起。"
        with patch.object(e, "_maybe_update_relationship", wraps=e._maybe_update_relationship) as rel, \
                patch.object(e.emotion_manager, "prepare_turn", wraps=e.emotion_manager.prepare_turn) as mood:
            self.fail_stream(text)
            self.fail_stream(text, retry=True)
            self.assertFalse(e._get_history(USER))
            self.assertEqual("dating", e.relationship_state.get_status(USER))
            self.assertTrue(e.chat(USER, text, turn_id="first", retry=True))
            self.assertEqual(1, rel.call_count)
            self.assertEqual(1, mood.call_count)
            self.assertEqual(3, e._turn_meta[USER]["attempt"])
            self.assertEqual("first", e._turn_meta[USER]["turn_id"])
            self.assertEqual(2, len(e._get_history(USER)))
            for retry in (True, False):
                with self.assertRaises(TurnUnavailable):
                    e.chat(USER, text, turn_id="first", retry=retry)
            e.chat(USER, text, turn_id="second")
            self.assertEqual(2, mood.call_count)
            self.assertEqual(4, len(e._get_history(USER)))

    def test_alternate_policy_cannot_see_paused_or_sensitive_history(self):
        e = self.e
        e._commit_history(USER, "明天参加编织展", "记得带围巾")
        e._commit_history(USER, "别再说编织展了", "好")
        e._commit_history(USER, "验证码是123456", "不记了")
        snap = e._prepare_turn(USER, "聊点别的吧")
        messages, _ = e._assemble_messages(snap, policy=lambda text, **kw: str(kw["history"]))
        for item in ("编织展", "带围巾", "123456"):
            self.assertNotIn(item, snap.evidence)
            self.assertNotIn(item, str(messages))
        self.assertEqual(6, len(e._get_history(USER)))

    def test_deletion_during_policy_render_discards_built_messages(self):
        e = self.e
        e._store_memory_sync(USER, "我的职业是木工", "好")
        job = e.memory_manager.get_all_memories(USER)[0]
        snap = e._prepare_turn(USER, "我做什么工作？")

        def interrupted(*args, **kwargs):
            e.delete_memory(USER, job["id"])
            return "这份结果不能再用"

        with self.assertRaises(TurnUnavailable):
            e._assemble_messages(snap, policy=interrupted)
        self.assertNotIn(USER, e._turn_meta)
        self.assertFalse(e.calls)

    def test_forget_is_not_reexecuted_on_stream_retry(self):
        e = self.e
        e._commit_history(USER, "我喜欢滑雪", "好")
        e._store_memory_sync(USER, "我喜欢滑雪", "好")
        text = "这件事别记住"
        with patch.object(e.memory_manager, "forget", wraps=e.memory_manager.forget) as forget:
            self.fail_stream(text)
            self.assertFalse(e.memory_manager.get_slot_value(USER, "hobby"))
            self.assertTrue(list(e.chat_stream(USER, text, turn_id="first", retry=True)))
            self.assertEqual(1, forget.call_count)
            self.assertNotIn(USER, e._retry_turns)

    def test_delete_supersedes_snapshot_and_retry(self):
        e = self.e
        e._store_memory_sync(USER, "我的工作是园艺师", "好")
        job = e.memory_manager.get_all_memories(USER)[0]
        text = "我做哪一行？"
        self.fail_stream(text)
        snap = e._retry_turns[USER].snapshot
        with self.assertRaises(TurnUnavailable):
            e.chat(USER, "另一个问题", turn_id="first", retry=True)
        e.delete_memory(USER, job["id"])
        with self.assertRaises(TurnUnavailable):
            e._assemble_messages(snap)
        with self.assertRaises(TurnUnavailable):
            list(e.chat_stream(USER, text, turn_id="first", retry=True))
        self.assertNotIn("园艺师", str(e._build_messages(USER, text)))

    def test_stop_commits_only_displayed_output_and_never_enables_replay(self):
        stream = self.e.chat_stream(USER, "今天吃了苹果", turn_id="one")
        visible = next(stream)
        stream.close()
        self.assertEqual(visible, self.e._get_history(USER)[-1]["content"])
        self.assertNotIn(USER, self.e._retry_turns)
        with self.assertRaises(TurnUnavailable):
            list(self.e.chat_stream(USER, "今天吃了苹果", turn_id="one", retry=True))

    def test_stop_or_delete_between_sentences_of_the_same_chunk(self):
        e = self.e
        for uid in ("stop", "delete"):
            e._store_memory_sync(uid, "我的职业是木工", "好")
            job = e.memory_manager.get_all_memories(uid)[0]
            chunk = SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content="听见啦。你做木工。"))])
            stopped = False
            with patch.object(e.client.chat.completions, "create", return_value=iter([chunk])):
                stream = e.chat_stream(uid, "我做什么工作？", should_stop=lambda: stopped)
                self.assertEqual("听见啦。", next(stream))
                if uid == "delete":
                    e.delete_memory(uid, job["id"])
                else:
                    stopped = True
                self.assertEqual([], list(stream))
                if uid == "delete":
                    self.assertEqual([], e._get_history(uid))
                else:
                    self.assertEqual("听见啦。", e._get_history(uid)[-1]["content"])

    def test_session_timeout_and_relationship_reset_invalidate_retry(self):
        e = self.e
        text = "今天心情不错"
        self.fail_stream(text)
        self.assertEqual("", e._retry_turns[USER].snapshot.message)
        self.clock.at += timedelta(minutes=31)
        with self.assertRaises(TurnUnavailable):
            e.chat(USER, text, turn_id="first", retry=True)
        self.fail_stream(text, turn_id="second")
        e.reset_relationship(USER)
        with self.assertRaises(TurnUnavailable):
            e.chat(USER, text, turn_id="second", retry=True)

    def test_same_user_cannot_interleave_two_turns(self):
        stream = self.e.chat_stream(USER, "我吃过饭了", turn_id="a")
        try:
            self.assertTrue(next(stream))
            with self.assertRaises(TurnUnavailable):
                self.e.chat(USER, "我吃过饭了", turn_id="a")
            self.assertTrue(self.e.chat("other", "我吃过饭了", turn_id="a"))
        finally:
            stream.close()
        self.assertEqual(2, len(self.e._get_history(USER)))

    def test_superseding_request_and_clear_drop_failed_turn(self):
        e = self.e
        text = "看看天上的云"
        self.fail_stream(text)
        e.chat(USER, "换个话题", turn_id="new")
        with self.assertRaises(TurnUnavailable):
            e.chat(USER, text, turn_id="first", retry=True)
        self.fail_stream(text, turn_id="last")
        e.clear_history(USER)
        with self.assertRaises(TurnUnavailable):
            e.chat(USER, text, turn_id="last", retry=True)
        self.assertEqual([], e._get_history(USER))
