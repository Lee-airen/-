import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import Clock, START, USER, isolated_clock, make_engine
from memory_manager import MemoryManager
from proactive_service import ProactiveService, daily_window_for
from response_policy import find_response_violations, paused_topics, proactive_paused


def user(text):
    return dict(role="user", content=text)


class DeliveryBoundaries(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.clock = Clock()
        self.root = Path(folder.name)
        scope = isolated_clock(self.clock)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.engine = make_engine(Path(folder.name), False)
        self.addCleanup(self.engine.client.close)
        self.service = ProactiveService(self.engine, Path(folder.name))
        window = daily_window_for(USER, START.date().isoformat())
        self.clock.at = START.replace(hour=9 if window == "morning" else 21)

    def restart(self):
        engine = make_engine(self.root, False)
        self.addCleanup(engine.client.close)
        return engine

    def test_pause_outlives_history_and_resumes_selectively(self):
        e = self.engine
        e._history._max_records = 2
        e._commit_history(USER, "别提我的面试了", "好")
        e._commit_history(USER, "不想聊陶艺展", "嗯")
        e._commit_history(USER, "室友面试过了", "嗯")
        e = self.restart()
        self.assertEqual({"面试", "陶艺展"}, set(e.pending_topics(USER)))
        e.clear_history(USER)
        e = self.restart()
        self.assertEqual([], e._get_history(USER))
        self.assertEqual((), e.pending_topics("another"))
        self.assertFalse(e.generate_proactive_message(USER, detail="面试")["message"])
        self.assertIn("space_pressure", e._reply_quality_violations(USER, "下午好", "面试怎么样？"))
        e._commit_history(USER, "我面试通过了", "好消息")
        self.assertEqual(("陶艺展",), self.restart().pending_topics(USER))
        e.clear_memories(USER)
        self.assertEqual((), self.restart().pending_topics(USER))

    def test_legacy_history_clear_and_failed_write(self):
        self.engine._history.append(USER, "user", "不要问比赛了")
        e = self.restart()
        e.clear_history(USER)
        with patch.object(e._history, "_save", side_effect=OSError):
            with self.assertRaises(OSError):
                e._commit_history(USER, "继续聊比赛吧", "好")
        self.assertEqual(("比赛",), e.pending_topics(USER))
        self.assertEqual([], e._history.load(USER))
        self.assertEqual(("比赛",), self.restart().pending_topics(USER))

    def test_clear_during_generation_discards_old_reply_even_on_failure(self):
        e = self.engine
        for mode in ("normal", "failure", "stream"):
            with self.subTest(mode=mode):
                e._commit_history(USER, "别再问我面试了", "好")

                def respond(**kwargs):
                    e.clear_history(USER)
                    if mode == "failure":
                        raise TimeoutError
                    part = SimpleNamespace(content="之前的草稿。")
                    result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                    return iter([result]) if kwargs.get("stream") else result

                with patch.object(e.client.chat.completions, "create", side_effect=respond):
                    text = "我的职业是木工"
                    reply = "".join(e.chat_stream(USER, text)) if mode == "stream" else e.chat(USER, text)
                self.assertFalse(reply)
                self.assertEqual([], e._get_history(USER))
                self.assertEqual(("面试",), self.restart().pending_topics(USER))
                self.assertIsNone(e.memory_manager.get_slot_value(USER, "job"))

    def test_private_topics_never_copied_to_checkpoint(self):
        e = self.engine
        for text in ("别提我的病历了", "别问验证码了", "别问花艺课了，不要记住"):
            e._commit_history(USER, text, "好")
        e.clear_history(USER)
        self.assertEqual((), self.restart().pending_topics(USER))
        data = (self.root / "histories.json").read_text(encoding="utf8")
        for word in ("病历", "验证码", "花艺课"):
            self.assertNotIn(word, data)

    def test_report_about_someone_else_never_closes_own_event(self):
        db = self.engine.memory_manager
        db.store_llm_facts(USER, [dict(slot="recent_event", value="明天面试",
                                      expires_at=self.clock.time()+5*86400)], raw="我明天面试")
        epoch = db.epoch(USER)
        for text in ("室友面试结束了", "我同学面试取消了", "朋友面试改到后天", "她面试通过了"):
            with self.subTest(text=text):
                self.assertFalse(db.update_events(USER, text))
                self.assertEqual("open", db.list_events(USER)[0]["status"])
                self.assertEqual(epoch, db.epoch(USER))
        db.store_llm_facts(USER, [dict(slot="recent_event", value="明天答辩")],
                           raw="我室友明天答辩", epoch=epoch)
        self.assertEqual(1, len(db.list_events(USER)))
        self.assertTrue(db.update_events(USER, "我的面试取消了"))
        self.assertEqual("cancelled", db.list_events(USER)[0]["status"])
        late = db.store_llm_facts(USER, [dict(slot="recent_event", value="明天面试")],
                                  raw="我的面试在明天", epoch=epoch)
        self.assertEqual("suppressed", late["status"])

    def test_pause_while_summarizing(self):
        e = self.engine
        e.histories[USER] = [dict(user("准备陶艺展"), ts=i+1) for i in range(60)]

        def summarize(*args):
            e._commit_history(USER, "别提陶艺展了", "好")
            return "陶艺展在周末"

        with patch.object(e, "_summarize_history", side_effect=summarize) as generate:
            e._run_summary_update(USER)
            e._run_summary_update(USER)
            self.assertEqual(1, generate.call_count)
        self.assertIsNone(e._summary_store.get(USER))
        with patch.object(e, "_maybe_update_summary") as schedule:
            e._build_messages(USER, "我吃过饭了")
            schedule.assert_not_called()
        e._commit_history(USER, "继续聊陶艺展吧", "好啊")
        with patch.object(e, "_summarize_history", return_value="筹备陶艺展"):
            e._run_summary_update(USER)
        self.assertEqual("筹备陶艺展", e._summary_store.get(USER)["summary"])

    def test_poll_during_stream_and_close(self):
        self.assertIsNotNone(self.service.plan(USER))
        stream = self.engine.chat_stream(USER, "别提陶艺展了")
        try:
            self.assertTrue(next(stream))
            self.assertIsNone(self.service.poll(USER)["message"])
        finally:
            stream.close()
        self.assertFalse(self.engine.delivery_state(USER))
        self.assertFalse(self.engine.chat_in_progress(USER))

    def test_poll_during_normal_request(self):
        observed = []
        original = self.engine.client.chat.completions.create

        def respond(**kwargs):
            observed.append(self.service.plan(USER))
            return original(**kwargs)

        with patch.object(self.engine.client.chat.completions, "create", side_effect=respond):
            self.engine.chat(USER, "我刚回来了")
        self.assertTrue(observed)
        self.assertFalse(any(observed))
        self.assertFalse(self.engine.chat_in_progress(USER))

    def test_commit_rechecks_actual_draft(self):
        self.clock.at -= timedelta(hours=6)
        self.engine._commit_history(USER, "别问陶艺展了", "好")
        self.engine._commit_history(USER, "去散步了", "嗯")
        self.clock.at += timedelta(hours=6)
        self.assertIsNotNone(self.service.plan(USER))
        with patch.object(self.engine, "generate_proactive_message",
                          return_value={"message": "陶艺展顺利吗？"}):
            self.assertIsNone(self.service.poll(USER)["message"])
        self.assertFalse(self.engine.delivery_state(USER))
        self.assertIsNotNone(self.service.plan(USER))

    def test_summary_and_recall_never_enter_rewrite(self):
        for stream in (False, True):
            uid = str(stream)
            self.engine._summary_store.save(uid, "陶艺展准备了蓝釉杯", 1)
            self.engine._commit_history(uid, "别问陶艺展了", "好")
            self.engine._commit_history(uid, "室友陶艺展结束了", "知道了")
            calls = []

            def generate(**kwargs):
                calls.append(str(kwargs["messages"]))
                part = SimpleNamespace(content="陶艺展顺利吗？")
                result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                return iter([result]) if kwargs.get("stream") else result

            with patch("chat_engine.select_recall_fact") as recall, \
                    patch.object(self.engine.client.chat.completions, "create", side_effect=generate):
                reply = ("".join(self.engine.chat_stream(uid, "说点别的吧")) if stream
                         else self.engine.chat(uid, "说点别的吧"))
            recall.assert_not_called()
            self.assertEqual(2, len(calls))
            self.assertNotIn("陶艺展", str(calls))
            self.assertNotIn("蓝釉杯", str(calls))
            self.assertTrue(reply)
            self.assertNotIn("陶艺展", reply)
            self.assertEqual(reply, self.engine._get_history(uid)[-1]["content"])


class Boundaries(unittest.TestCase):
    def test_paused_history_is_not_an_input_or_an_invitation(self):
        with tempfile.TemporaryDirectory() as folder:
            engine = make_engine(Path(folder), False)
            self.addCleanup(engine.client.close)
            engine._commit_history(USER, "我明天参加陶艺展", "记得带蓝釉杯")
            engine._commit_history(USER, "别提陶艺展了", "好")
            engine._commit_history(USER, "室友的陶艺展结束了", "嗯")
            history = engine._get_history(USER)
            messages = str(engine._build_messages(USER, "我回来了"))
            self.assertNotIn("陶艺展", messages)
            self.assertNotIn("蓝釉杯", messages)
            self.assertIn("蓝釉杯", str(history))
            self.assertIn("space_pressure", find_response_violations(
                "陶艺展怎么样了？", "我回来了", history=history))
            self.assertFalse(engine.generate_proactive_message(USER, detail="陶艺展")["message"])
            self.assertIn("蓝釉杯", str(engine._build_messages(USER, "继续聊陶艺展吧")))

    def test_other_people_do_not_reopen(self):
        for topic, other in (("考试", "室友考试过了"), ("面试", "同学的面试有消息了"),
                             ("比赛", "我朋友比赛结束了"), ("答辩", "如果我答辩过了呢"),
                             ("排练", "她说“继续聊排练吧”")):
            with self.subTest(other=other):
                history = [user("别提我的" + topic + "了"), user(other)]
                self.assertTrue(proactive_paused(history, "今天的" + topic))
                self.assertFalse(proactive_paused(history, "去散步"))
                self.assertEqual((), paused_topics(history, "我们继续聊" + topic + "吧"))

    def test_personal_update_only_reopens_one(self):
        for text in ("别提考试、面试了", "别再提考试了，也别问面试了"):
            self.assertEqual(("面试",), paused_topics([user(text)], "我考试过了"))
        history = [user("不想聊考试"), user("别问面试了")]
        for text in ("我的考试过了", "考试有新消息了", "说回我的考试"):
            self.assertEqual(("面试",), paused_topics(history, text))
            self.assertFalse(proactive_paused(history + [user(text)], "考试"))
        self.assertEqual(("*",), paused_topics([user("换个话题")], "同事说可以聊了"))

    def test_both_job_paths_and_restart(self):
        for source in ("rule", "llm"):
            for initial in (None, "钟表师"):
                with self.subTest(source=source, initial=initial), tempfile.TemporaryDirectory() as folder:
                    db = MemoryManager(folder, False)
                    if initial:
                        db.store_facts("u", [user("我的职业是" + initial)])
                    for text, value, expected in (
                        ("我做课程设计", "课程设计", initial),
                        ("我做毕业设计", "设计", initial),
                        ("今晚我做翻译", "翻译", initial),
                        ("我帮同学做海报设计", "海报设计", initial),
                        ("我做宣传册设计", "宣传册设计", initial),
                        ("我是一名球迷", "球迷", initial),
                        ("我是一名配音演员", "配音演员", "配音演员"),
                        ("我的职业是完稿师", "完稿师", "完稿师"),
                        ("我做翻译", "翻译", "完稿师"),
                        ("我现在的职业是翻译", "翻译", "翻译"),
                        ("我转行做园艺师了", "园艺师", "园艺师"),
                    ):
                        if source == "rule":
                            db.store_facts("u", [user(text)])
                        else:
                            db.store_llm_facts("u", [dict(slot="job", value=value)], raw=text)
                        db = MemoryManager(folder, False)
                        self.assertEqual(expected, db.get_slot_value("u", "job"), text)

    def test_late_job_after_first_write_and_deletion(self):
        with tempfile.TemporaryDirectory() as folder:
            db = MemoryManager(folder, False)
            for text in ("我的工作是木工", "我的工作是编辑"):
                epoch = db.epoch("u")
                db.store_facts("u", [user(text)])
                result = db.store_llm_facts("u", [dict(slot="job", value="园丁")],
                                            raw="我的工作是园丁", epoch=epoch)
                self.assertEqual("suppressed", result["status"])
            epoch = db.epoch("u")
            db.delete_memory("u", db.get_all_memories("u")[0]["id"])
            db.store_llm_facts("u", [dict(slot="job", value="编辑")],
                               raw="我的工作是编辑", epoch=epoch)
            self.assertIsNone(MemoryManager(folder, False).get_slot_value("u", "job"))
