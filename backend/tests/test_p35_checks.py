import unittest
import tempfile
from pathlib import Path
from acceptance.p1_continuity import make_engine, USER
from response_policy import paused_topics, decide_turn, build_turn_response_policy, find_response_violations
from turn_context import contextualize
from memory_intent import question_slots


class ValidationRegressions(unittest.TestCase):
    def test_generic_return_is_not_a_trip_or_topic_permission(self):
        for reply in ("这一趟感觉怎么样？", "那件事有结果了吗？", "进度怎么样了？"):
            self.assertIn("paused_followup", find_response_violations(
                reply, "我回来了。", pending=("比赛",), mode="return"))
        self.assertNotIn("paused_followup", find_response_violations(
            "最近还好吗？", "我回来了。", pending=("比赛",), mode="return"))
        self.assertNotIn("paused_followup", find_response_violations(
            "进度怎么样了？", "我回来了。", mode="invited_return"))
    def test_editor_preserves_original_message_in_history(self):
        with tempfile.TemporaryDirectory() as folder:
            e = make_engine(Path(folder), False)
            self.addCleanup(e.client.close)
            e._commit_history(USER, "下一条是对白，帮我改成客气一点的。", "发原文吧。")
            text = "我先走啦。"
            messages = e._build_messages(USER, text)
            self.assertEqual("edit_text", e._turn_meta[USER]["intent"])
            self.assertIn("原文："+text, messages[-1]["content"])
            self.assertNotIn("### 语气示范", messages[0]["content"])
            self.assertNotIn("画完再吃饭", messages[0]["content"])
            e.chat(USER, text)
            self.assertEqual(text, e._get_history(USER)[-2]["content"])

    def test_memory_source_rules_and_order(self):
        with tempfile.TemporaryDirectory() as folder:
            e = make_engine(Path(folder), False)
            self.addCleanup(e.client.close)
            db = e.memory_manager
            db.store_llm_facts(USER, [dict(slot="job", value="灯光师")])
            query = "小星姐，我靠什么谋生？"
            msgs = e._build_messages(USER, query)
            self.assertIn("求证", msgs[-2]["content"])
            self.assertIn("灯光师", msgs[-2]["content"])
            self.assertNotIn("灯光师", msgs[0]["content"])
            self.assertIn("fact_overreach", e._reply_quality_violations(USER, query, "你曾经说过是灯光师。"))
            e._store_memory_sync(USER, "我的职业是磨镜师", "好")
            msgs = e._build_messages(USER, query)
            self.assertIn("已确认", msgs[-2]["content"])
            self.assertIn("磨镜师", msgs[-2]["content"])
            self.assertNotIn("灯光师", str(msgs))

    def test_address_does_not_change_who_owns_a_fact(self):
        for prefix in ("小星，", "小星姐：", "小星 "):
            self.assertEqual({"job"}, question_slots(prefix+"我靠什么谋生？"))
            self.assertEqual(set(), question_slots(prefix+"我室友的职业是什么？"))
        self.assertEqual(set(), question_slots("小星的爱好和我的一样吗？"))
        self.assertEqual({"dislike"}, question_slots("我做饭得去掉哪种配料？"))
        self.assertEqual(set(), question_slots("我的朋友要避开哪种菜？"))

    def test_return_is_about_own_project_not_someone_elses(self):
        for topic, activity in (("摊位", "申请"), ("演奏会", "筹备"), ("展台", "负责")):
            history = [dict(role="user", content="先别提"+topic+"了")]
            for prefix in ("我帮同学", "我朋友", "妹妹", "我听说她"):
                self.assertEqual((topic,), paused_topics(history, prefix+activity+"的"+topic+"结束了"))
            self.assertEqual((topic,), paused_topics(history, "我"+activity+"的"+topic+"结束了吗？"))
            self.assertEqual((), paused_topics(history, "我上次"+activity+"的"+topic+"终于结束了"))

    def test_edit_only_when_the_immediately_requested_task_applies(self):
        history = [dict(role="user", content="下一段是文案，请帮我润色。", ts=1),
                   dict(role="assistant", content="发来看看。", ts=2)]
        for text, start, expected in (("那我就不打扰你了。", 0, "edit_text"),
                                      ("我先走啦。", 3, ""), ("别打扰我。", 0, ""),
                                      ("我不发了，我先走啦。", 0, "")):
            intent = contextualize(decide_turn(text, history), text, history, start, False)
            self.assertEqual(expected, intent.mode)
            if expected:
                self.assertIn("文字", build_turn_response_policy(text, intent=intent))
                self.assertTrue(intent.quiet)

    def test_request_for_a_draft_is_not_an_invitation_to_invent_source_details(self):
        for text in ("出发前帮我写个开头。", "请你给乐队取个名字。", "给市集想一句标语。"):
            intent = contextualize(decide_turn(text), text, [], 0, False)
            self.assertEqual("draft", intent.mode)
        for text in ("别帮我写标题。", "我给组员起个名字就走了，先不聊了。"):
            self.assertNotEqual("draft", contextualize(decide_turn(text), text, [], 0, False).mode)
