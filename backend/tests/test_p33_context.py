"""Development contrasts on isolated snapshots, without a provider connection."""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from acceptance.p1_continuity import Clock, USER, isolated_clock, make_engine
from fact_extractor import memory_extraction_candidate
from memory_manager import MemoryManager


class ContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = Clock()
        scope = isolated_clock(self.clock)
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.e = make_engine(Path(tmp.name), False)
        self.addCleanup(self.e.client.close)

    def render(self, user, assistant, current, gap=0, uid=USER):
        self.e._commit_history(uid, user, assistant)
        self.clock.at += timedelta(seconds=gap)
        messages = self.e._build_messages(uid, current)
        return self.e._turn_meta[uid]["intent"], "\n".join(
            m["content"] for m in messages if m["role"] == "system")

    def test_short_drafting_requests_and_local_revision(self):
        for request in ("帮我写句开场白。", "麻烦你拟一句吧。", "请你写一条短信。"):
            self.assertEqual("draft", self.render("在吗", "在", request)[0])
            mode, prompt = self.render(request, "欢迎回来。", "再亲切一点。")
            self.assertEqual("draft", mode)
            self.assertIn("别替他添加", prompt)
            self.assertNotEqual("draft", self.render(request, "欢迎回来。", "再吃一点。")[0])
        self.assertNotEqual("draft", self.render("聊聊电影。", "好", "再亲切一点。")[0])
        self.assertEqual("listen", self.render("唉", "嗯", "先别出主意。")[0])

    def test_guess_review_vs_new_guess(self):
        self.assertEqual("review_guess", self.render("我怀疑在下雪。", "嗯", "哪句是我的推测？")[0])
        self.assertNotEqual("review_guess", self.render("来玩游戏。", "好", "你想让我猜哪个？")[0])

    def test_open_question_after_choice_or_listening(self):
        for question in ("你说呢？", "你觉得呢？"):
            mode, prompt = self.render("陶杯和玻璃杯二选一，交给你选。", "让我想想。", question)
            self.assertEqual("choose", mode)
            self.assertIn("理由", prompt)
            mode, prompt = self.render("他们没听我的解释，我只想让你听我说。", "是有些委屈。", question)
            self.assertEqual("listen", mode)
            self.assertNotIn("先说自己的判断", prompt)

    def test_explicit_resume_invites_a_reaction_without_overriding_listening(self):
        e = self.e
        e._commit_history(USER, "先别问合奏了。", "好。")
        e.clear_history(USER)
        e._commit_history(USER, "室友的合奏结束了，她很开心。", "真好。")
        prompt = str(e._build_messages(USER, "说回我的合奏吧。"))
        self.assertEqual("resume_topic", e._turn_meta[USER]["intent"])
        self.assertIn("联想或看法", prompt)
        self.assertEqual(("合奏",), e.pending_topics(USER))
        for text, expected in (("说回我的合奏吧，先听我说。", "listen"),
                               ("继续聊合奏吧，帮我想两个办法。", "help"),
                               ("我的合奏终于成功了！", "share")):
            e._build_messages(USER, text)
            self.assertEqual(expected, e._turn_meta[USER]["intent"])
        e._build_messages(USER, "室友说回她的合奏。")
        self.assertNotEqual("resume_topic", e._turn_meta[USER]["intent"])

    def test_permission_is_local_to_an_actual_offer(self):
        for answer in ("可以了。", "可以"):
            mode, prompt = self.render("排练老忘词。", "现在可以给你一点建议吗？", answer)
            self.assertEqual("help", mode)
            self.assertNotIn("只是短短应了一声", prompt)
            mode, _ = self.render("再给我一个办法。", "可以先把台词分段练。", answer)
            self.assertNotEqual("help", mode)
        for gap in (3600, 86400):
            mode, _ = self.render("老是走神。", "要不要我给你一些建议？", "可以", gap)
            self.assertNotEqual("help", mode)
        mode, _ = self.render("聊聊今天吧。", "你觉得这个建议好吗？", "可以", 1)
        self.assertNotEqual("help", mode)

    def test_return_invitation_does_not_override_pause(self):
        mode, prompt = self.render("等我回来再问我排练进度。", "好。", "我回来了。", 3600)
        self.assertEqual("invited_return", mode)
        self.assertNotIn("本轮不要主动回顾旧事", prompt)
        self.assertIn("不预设结果", prompt)
        mode, prompt = self.render("回来以后别问排练了。", "好。", "我回来了。", 3600)
        self.assertEqual("return", mode)
        self.assertNotIn("排练进度", prompt)
        mode, _ = self.render("等我回来问我进度。", "嗯。", "我回来了，先让我静静。", uid="other")
        self.assertNotEqual("invited_return", mode)
        mode, _ = self.render("我室友回来问我考试成绩。", "嗯。", "我回来了。", uid="third")
        self.assertEqual("return", mode)
        mode, _ = self.render("等我回来问我读书进度。", "好。", "我回来了。", 8*86400, uid="late")
        self.assertEqual("return", mode)

    def test_filtered_message_does_not_restore_an_old_permission(self):
        self.e._commit_history(USER, "等我回来问我读书进度。", "好。")
        self.e._commit_history(USER, "验证码是123456", "不记。")
        messages = self.e._build_messages(USER, "我回来了")
        self.assertEqual("return", self.e._turn_meta[USER]["intent"])
        self.assertNotIn("123456", str(messages))

    def test_change_of_subject_does_not_transfer_a_decision(self):
        mode, _ = self.render("开幕时间还没定。", "嗯。", "那旅行的日期定了吗？")
        self.assertNotEqual("review_open", mode)
        mode, _ = self.render("她说“还没决定”。", "好。", "定了吗？")
        self.assertNotEqual("review_open", mode)

    def test_selection_is_not_completion(self):
        text = "这就算定了？"
        self.render("就按这个方案定了。", "嗯。", text)
        check = self.e._reply_quality_violations
        self.assertIn("unconfirmed_decision", check(USER, text, "我们已经录完了。"))
        for reply in ("我们已经选定了。", "我们录完了吗？", "等我们录完了再听。"):
            self.assertNotIn("unconfirmed_decision", check(USER, text, reply))

    def test_rewrite_can_recover_the_actual_proposal(self):
        self.e._commit_history(USER, "画面的背景怎么处理？", "我想试试留白。")
        self.e._commit_history(USER, "先当备选，还没定。", "好。")
        answers = iter(["我们已经敲定了。", "留白是我提的，还是备选。"])
        def generate(**kwargs):
            part = SimpleNamespace(content=next(answers))
            return SimpleNamespace(choices=[SimpleNamespace(message=part)])
        with patch.object(self.e.client.chat.completions, "create", side_effect=generate) as calls:
            reply = self.e.chat(USER, "这就算定了？")
        self.assertEqual("留白是我提的，还是备选。", reply)
        self.assertEqual(2, calls.call_count)
        self.assertNotIn("我们已经敲定了", str(self.e._get_history(USER)))

    def test_opinion_and_unrequested_advice_stay_distinct(self):
        mode, prompt = self.render("我挺喜欢这个构图。", "嗯。", "说说你自己的看法。")
        self.assertEqual("discuss", mode)
        self.assertIn("赞同和不同意都可以", prompt)
        mode, _ = self.render("我只想有人听，不用给建议。", "嗯。", "你说呢？")
        self.assertEqual("listen", mode)

    def test_cross_day_proposal_choice_and_no_new_commitment(self):
        for i, (subject, proposal) in enumerate((("画里的窗户", "留一盏黄灯"), ("播客第一期", "采访修琴师"))):
            for chosen in (False, True):
                uid = f"topic-{i}-{chosen}"
                self.e._commit_history(uid, subject + "有什么想法？", "我提议" + proposal + "。")
                before = self.e.memory_manager.list_events(uid)
                mode, prompt = self.render("好，就按这个方案定了。" if chosen else "先当备选，还没定。",
                                           "好。", "这就算定了？", 86400, uid)
                self.assertEqual("review_choice" if chosen else "review_open", mode)
                self.assertIn("提出", prompt)
                self.assertIn("相隔 1 天", prompt)
                self.assertNotIn("知夏在问他自己的事", prompt)
                self.assertEqual(before, self.e.memory_manager.list_events(uid))
                self.assertFalse(self.e.calls)

    def test_current_request_overrides_session_preference(self):
        uid = "scope"
        self.e._commit_history(uid, "接下来都简短一点。", "好。")
        for text, style in (("讲讲配色。", "brief"), ("这次请详细说说。", "detail"), ("换个例子。", "brief")):
            self.e._build_messages(uid, text)
            self.assertEqual(style, self.e._turn_meta[uid]["reply_length"])
            self.e._commit_history(uid, text, "嗯。")
        self.clock.at += timedelta(days=1)
        self.e._build_messages(uid, "再说说吧。")
        self.assertFalse(self.e._turn_meta[uid]["reply_length"])
        self.assertIsNone(self.e.memory_manager.get_slot_value(uid, "hobby"))

    def test_context_experiments_can_be_disabled_separately(self):
        with patch("turn_context.FOLLOWUPS", False):
            mode, _ = self.render("你来选。", "让我想想。", "你说呢？")
            self.assertFalse(mode)
            mode, _ = self.render("还没定。", "嗯。", "定了吗？")
            self.assertEqual("review_open", mode)
        with patch("turn_context.DISCUSSION", False), patch("turn_context.LENGTH", False):
            mode, _ = self.render("还没定。", "嗯。", "定了吗？")
            self.assertFalse(mode)
            self.e._build_messages(USER, "请详细说说。")
            self.assertFalse(self.e._turn_meta[USER]["reply_length"])

    def test_reply_style_is_not_a_hobby_even_on_late_extraction(self):
        e = self.e
        for text, value in (("我喜欢简短的回答。", "简短的回答"),
                            ("今天我喜欢简短一点的回复。", "简短"),
                            ("这次我喜欢详细讲解。", "详细讲解")):
            with self.subTest(text=text):
                self.assertFalse(memory_extraction_candidate(text))
                e._store_memory_sync(USER, text, "嗯。")
                e.memory_manager.store_llm_facts(USER, [dict(slot="hobby", value=value)], raw=text)
                self.assertIsNone(e.memory_manager.get_slot_value(USER, "hobby"))
        e._build_messages(USER, "我喜欢简短的回答。")
        self.assertEqual("brief", e._turn_meta[USER]["reply_length"])

    def test_style_filter_preserves_other_interests_and_restart(self):
        db = self.e.memory_manager
        text = "我喜欢简短的回答，我喜欢画画。"
        self.assertTrue(memory_extraction_candidate(text))
        self.e._store_memory_sync(USER, text, "嗯。")
        db.store_llm_facts(USER, [dict(slot="hobby", value="简短的回答")], raw=text)
        self.e._store_memory_sync(USER, "我喜欢简短的诗。", "嗯。")
        again = MemoryManager(self.e._data_dir, False)
        self.assertEqual({"画画", "简短的诗"}, {f["value"] for f in again.get_all_memories(USER)
                                             if f["slot"] == "hobby"})

    def test_old_style_hobby_hidden_without_rewriting_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory_facts.json"
            row = dict(id="old", slot="hobby", value="简短的回复", raw="我喜欢简短的回复")
            path.write_text(json.dumps({"version": 1, "users": {USER: [row]}}), encoding="utf8")
            before = path.read_bytes()
            db = MemoryManager(tmp, False)
            self.assertIsNone(db.get_slot_value(USER, "hobby"))
            self.assertEqual(before, path.read_bytes())

    def test_choice_request_not_treated_as_profile_question(self):
        _, prompt = self.render("候选是纸张和木板。", "都能画。", "我该怎么选？")
        self.assertNotIn("知夏在问他自己的事", prompt)
        self.assertIn("理由", prompt)
        self.assertIn("知夏在问他自己的事", str(self.e._build_messages(USER, "我做什么工作？")))

    def test_unsupported_resolution_rewrites_before_display(self):
        for stream in (False, True):
            uid = str(stream)
            self.e._commit_history(uid, "还没决定，只是备选。", "好。")
            calls = []

            def generate(**kw):
                calls.append(kw)
                part = SimpleNamespace(content="我们已经决定了。")
                result = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
                return iter([result]) if kw.get("stream") else result

            with patch.object(self.e.client.chat.completions, "create", side_effect=generate):
                text = "那就定了吗？"
                reply = "".join(self.e.chat_stream(uid, text)) if stream else self.e.chat(uid, text)
            self.assertEqual(2, len(calls))
            self.assertNotIn("已经决定", reply)
            self.assertIn("备选", reply)
            self.assertEqual(reply, self.e._get_history(uid)[-1]["content"])
            self.assertEqual("fallback", self.e._get_history(uid)[-1]["source"])
            self.clock.at += timedelta(hours=3)
            self.assertNotIn(reply, str(self.e._build_messages(uid, "继续聊之前的思路吧")))
            with patch.object(self.e.client.chat.completions, "create") as summarize:
                summarize.return_value.choices = [SimpleNamespace(message=SimpleNamespace(content="尚未决定"))]
                self.e._summarize_history("", self.e._get_history(uid))
                self.assertNotIn(reply, str(summarize.call_args.kwargs["messages"]))
