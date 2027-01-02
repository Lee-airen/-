import sys
import unittest
from unittest.mock import patch
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from response_policy import (  # noqa: E402
    DATING_GREETING_FALLBACKS,
    FACT_SAFE_FALLBACKS,
    LOW_ENERGY_FALLBACKS,
    build_greeting_prefix,
    build_turn_response_policy,
    build_retry_instruction,
    detect_exit_intent,
    extract_greeting_word,
    greeting_tail_pool,
    pick_greeting_tail_fallback,
    find_response_violations,
    repair_unresolved_style,
    is_farewell_message,
    is_greeting_message,
    is_low_energy_message,
)


def assistant(text):
    return {"role": "assistant", "content": text}


class MessageModeTests(unittest.TestCase):
    def test_greeting_detection_covers_daily_variants_not_questions(self):
        for text in (
            "小星姐，中午好啊",
            "小星姐，晚上好",
            "小星，下午好呀",
            "知夏，早上好哦",
            "小星姐，早安",
            "中午好呀～",
            "晚上好！",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_greeting_message(text))
        for text in (
            "小星姐，中午好累啊",
            "晚上好，你觉得艺术应该怎样？",
            "我喜欢你",
            "嗯嗯",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_greeting_message(text))

    def test_low_energy_detection(self):
        for text in ("嗯", "嗯嗯", "哦哦", "哈哈", "哈哈哈", "还好吧", "还行吧", "好吧", "好的", "知道了", "随便", "都行", "我知道了", "嗯嗯。"):
            with self.subTest(text=text):
                self.assertTrue(is_low_energy_message(text))
        for text in ("我喜欢你", "今天有点累", "哈哈，我很难过", "嗯，我想考研", "晚安", "中午好啊"):
            with self.subTest(text=text):
                self.assertFalse(is_low_energy_message(text))

    def test_farewell_detection(self):
        for text in ("晚安", "晚安啦知夏", "拜拜", "我去忙了", "先睡了", "我要去洗澡了", "下次聊"):
            with self.subTest(text=text):
                self.assertTrue(is_farewell_message(text))
        self.assertFalse(is_farewell_message("晚安是什么意思"))
        self.assertFalse(is_farewell_message("我喜欢你"))


class TurnResponsePolicyTests(unittest.TestCase):
    def test_low_energy_reply_forbids_question_and_forces_statement(self):
        policy = build_turn_response_policy("嗯嗯", "dating", history=[assistant("活动结束了？")])
        self.assertIn("用1句（最多2句）接住就行", policy)
        self.assertIn("可以带一点陪伴感或自己的状态", policy)
        self.assertIn("嗯，好。", policy)
        self.assertIn("不要复读问候、不要追加或反问任何问题", policy)
        self.assertIn("恋人口吻", policy)
        self.assertNotIn("知夏在向你问好", policy)

    def test_greeting_is_not_parrot_plus_checkup_question(self):
        policy = build_turn_response_policy("小星姐，中午好啊", "dating", history=[])
        self.assertIn("知夏在向你问好", policy)
        self.assertIn("别做礼貌的问候复读机", policy)
        self.assertIn("带一点真实的惦记、想他或贴近的关心", policy)
        self.assertNotIn("必须实际写出“知夏”", policy)
        self.assertNotIn("只用1句（最多2句）", policy)

    def test_farewell_does_not_start_new_topic_or_ask(self):
        policy = build_turn_response_policy("晚安", "dating", history=[])
        self.assertIn("不挽留、不追问、不新开话题", policy)
        self.assertIn("不说“记得回来找我/有空再来找我”这类施压的话", policy)

    def test_ordinary_reply_has_anti_assistant_style(self):
        policy = build_turn_response_policy("今天复习有点累", "dating", history=[])
        self.assertIn("不要用“这很常见/别想太多/加油”等通用客服或人生导师模板", policy)
        self.assertIn("不要习惯性地每轮用问句收尾", policy)
        self.assertIn("只有确实好奇或需要确认时才问", policy)
        # 允许短、犹豫、不确定：不必每轮都给完整答案或建议。
        self.assertIn("拿不准就直说“不知道诶”或“让我想想”", policy)
        self.assertIn("不用每轮都给完整答案或建议", policy)
        # 不做旁白式点评（基线里出现过“话只说了两个字”）。
        self.assertIn("别像旁白一样点评他这句话的长短或语气", policy)
        # 不要求长篇大论，但也不许只剩“嗯/知道了/好”：该有反应的时候要有自己的情绪或态度。
        self.assertIn("也别只丢一个“嗯/知道了/好”", policy)
        self.assertIn("该有反应的时候别只剩客套", policy)
        self.assertIn("安静陪着时简短也可以", policy)
        # 线上聊天：不写线下动作/出门假设。
        self.assertIn("这是线上文字聊天，不写“过来/凑近/路上注意安全”这类线下动作或出门假设", policy)
        # 单字歧义：一个词先轻轻问怎么了。
        self.assertIn("他只发了半句或一个词", policy)
        # 多气泡：想连发时直接换行、每条一行、最多 3 条
        self.assertIn("想连发时直接换行，每条单独一行（最多 3 条）", policy)
        self.assertIn("同一句话别跨行", policy)
        # 低能量/道别轮不鼓励连发
        self.assertNotIn("想连发时直接换行", build_turn_response_policy("嗯嗯", "dating", history=[]))
        self.assertNotIn("想连发时直接换行", build_turn_response_policy("晚安", "dating", history=[]))

    def test_ping_message_is_not_treated_as_cold_dating_greeting(self):
        # “在吗”只是喊人，回“在的，怎么啦？”不应被判冷问候
        self.assertEqual(
            find_response_violations("在的，怎么啦？", "在吗", "dating", history=[]),
            [],
        )
        # 正式问候仍要求温度
        self.assertIn(
            "dating_greeting_cold",
            find_response_violations("晚上好呀。今天过得怎么样？", "小星姐，晚上好呀", "dating", history=[]),
        )

    def test_greeting_policy_tells_model_not_to_correct_time_of_day(self):
        policy = build_turn_response_policy("小星姐，中午好啊", "dating", history=[])
        self.assertIn("不要纠正时间差", policy)

    def test_transition_turn_asks_for_short_wechat_style_reply(self):
        policy = build_turn_response_policy(
            "我们分手吧，还是做朋友吧", "dating", history=[], transition_changed=True
        )
        self.assertIn("这轮关系刚发生变化", policy)
        self.assertIn("不要写成声明、总结或大段抒情", policy)
        without = build_turn_response_policy(
            "我们分手吧，还是做朋友吧", "dating", history=[], transition_changed=False
        )
        self.assertNotIn("这轮关系刚发生变化", without)

    def test_breakup_turn_respects_decision_without_interrogation(self):
        policy = build_turn_response_policy(
            "我们分手吧，还是做朋友吧", "friends", history=[],
            transition_changed=True, previous_status="dating",
        )
        self.assertIn("这轮知夏提出分手/退回朋友", policy)
        self.assertIn("尊重他的决定", policy)
        self.assertIn("不追问原因", policy)
        self.assertNotIn("必须输出两行短消息", policy)

    def test_turn_policy_gives_short_tone_examples_per_scene(self):
        # 用一两句“像这样”的示范替代纯禁令，模型更容易抓住口吻。
        for message in ("嗯嗯", "小星姐，中午好啊", "今天复习有点累"):
            with self.subTest(message=message):
                policy = build_turn_response_policy(message, "dating", history=[])
                self.assertIn("像这样：", policy)

    def test_farewell_examples_are_optional_but_boundaries_always_apply(self):
        for flexible in (False, True):
            with patch("tone_samples.FLEXIBLE_FAREWELL", flexible):
                policy = build_turn_response_policy("晚安", "dating", history=[])
                self.assertEqual(not flexible, "像这样：" in policy)
                self.assertIn("不挽留、不追问、不新开话题", policy)

    def test_question_streak_nudges_away_from_ending_with_question(self):
        q_history = [
            assistant("今天过得怎么样？"),
            assistant("那你呢"),
            assistant("还好吗？"),
        ]
        policy = build_turn_response_policy("今天复习有点累", "dating", history=q_history)
        self.assertIn("最近几条回复你都是用问句收尾的", policy)
        self.assertIn("这一轮不用提问", policy)
        self.assertIn("说说你自己的感受或想法", policy)
        # 只是轻提醒，不是硬约束：不产生新违规码，也不影响自检放行
        self.assertEqual(
            find_response_violations(
                "今天复习辛苦了，先歇会儿。", "今天复习有点累", "dating", history=q_history
            ),
            [],
        )
        self.assertEqual(
            find_response_violations(
                "今天复习辛苦了，先歇会儿？", "今天复习有点累", "dating", history=q_history
            ),
            [],
        )

        # 只连续 2 条问句不提醒
        two = [assistant("今天过得怎么样？") for _ in range(2)]
        self.assertNotIn(
            "最近几条回复你都是用问句收尾的",
            build_turn_response_policy("今天复习有点累", "dating", history=two),
        )
        # 最近一条不是问句就中断统计
        mixed = [
            assistant("今天过得怎么样？"),
            assistant("今天过得怎么样？"),
            assistant("那就先歇会儿。"),
        ]
        self.assertNotIn(
            "最近几条回复你都是用问句收尾的",
            build_turn_response_policy("今天复习有点累", "dating", history=mixed),
        )
        # 低能量、道别、边界冷却不叠加这条提醒
        for message in ("嗯嗯", "晚安"):
            with self.subTest(message=message):
                self.assertNotIn(
                    "最近几条回复你都是用问句收尾的",
                    build_turn_response_policy(message, "dating", history=q_history),
                )
        self.assertNotIn(
            "最近几条回复你都是用问句收尾的",
            build_turn_response_policy(
                "你住几号楼", "dating", history=q_history, boundary_cooldown=True
            ),
        )
        # 问候轮同样适用（不打断问候分支的既有要求）
        greeting_policy = build_turn_response_policy(
            "小星姐，中午好啊", "dating", history=q_history
        )
        self.assertIn("最近几条回复你都是用问句收尾的", greeting_policy)
        self.assertIn("别做礼貌的问候复读机", greeting_policy)

    def test_no_mechanical_name_or_intimacy_cadence_in_policy(self):
        """已删除按轮次强查称呼/亲昵的规则：普通日常回复不再被逼着叫“知夏”或表白。"""
        cold_history = [assistant("那就先歇一会儿。") for _ in range(8)]
        policy = build_turn_response_policy("今天还好", "dating", history=cold_history)
        self.assertNotIn("最近几轮你的话偏日常", policy)
        self.assertNotIn("最近一两条回复都没实际称呼他", policy)
        self.assertNotIn("务必", policy)
        self.assertIn("恋人口吻", policy)

        # 连续多轮没有称呼、没有亲昵词，也不再被判违规或触发重写。
        self.assertEqual(
            find_response_violations("那就慢慢来吧。", "今天还好", "dating", history=cold_history),
            [],
        )

    def test_relationship_status_changes_tone_guidance(self):
        secret = build_turn_response_policy("今天还好", "secret_crush", history=[])
        self.assertIn("心意还没挑明", secret)
        self.assertIn("别自行以女朋友自居", secret)
        self.assertNotIn("恋人口吻", secret)

        friends = build_turn_response_policy("今天还好", "friends", history=[])
        self.assertIn("目前以朋友相处", friends)
        self.assertIn("不叫亲爱的/宝贝", friends)
        self.assertNotIn("恋人口吻", friends)

        dating = build_turn_response_policy("今天还好", "dating", history=[])
        self.assertIn("恋人口吻", dating)
        self.assertIn("不是普通陪聊或客服", dating)

    def test_boundary_cooldown_suppresses_intimacy_but_keeps_fact_boundary(self):
        policy = build_turn_response_policy(
            "你住几号楼", "dating", history=[], boundary_cooldown=True
        )
        self.assertIn("本轮仍处于边界保护模式", policy)
        self.assertNotIn("恋人口吻", policy)
        self.assertIn("事实边界", policy)
        self.assertIn("不自行添加没提供过的动作", policy)

    def test_fact_boundary_present_for_every_normal_mode(self):
        for text in ("小星姐，中午好啊", "嗯嗯", "晚安", "今天考试没考好，我很难过"):
            with self.subTest(text=text):
                policy = build_turn_response_policy(text, "dating", history=[])
                self.assertIn("### 事实边界（每轮必须遵守）", policy)
                self.assertIn("不替他推断累坏了、没考好或明天要早起", policy)
                self.assertIn("不自行添加没提供过的动作、食物、去处、物件或课程细节", policy)
                self.assertIn("共同回忆、约定、见面、买票、送礼等既成事实同样必须有出处", policy)
                self.assertIn("宁可少说一个细节", policy)

    def test_empty_message_has_no_policy(self):
        self.assertIsNone(build_turn_response_policy("   ", "dating"))


class ResponseViolationTests(unittest.TestCase):
    def test_generic_greeting_is_flagged_but_warm_ones_pass(self):
        for bad in ("晚上好呀。今天过得怎么样？", "晚上好，知夏。"):
            with self.subTest(bad=bad):
                violations = find_response_violations(
                    bad, "小星姐，晚上好啊", "dating", history=[], transition_changed=True
                )
                self.assertIn("dating_greeting_cold", violations)
        for good in (
            "知夏，晚上好呀。看到你消息，我心里就软下来了。",
            "晚上好呀。刚想起咱们约的那场电影，我还挺期待和你一起看的。",
        ):
            with self.subTest(good=good):
                self.assertNotIn(
                    "dating_greeting_cold",
                    find_response_violations(
                        good, "小星姐，晚上好啊", "dating", history=[], transition_changed=True
                    ),
                )

    def test_low_energy_question_or_greeting_echo_is_flagged(self):
        for bad in ("要不要喝点热的？", "那你呢？", "晚上好呀。早点休息。"):
            with self.subTest(bad=bad):
                violations = find_response_violations(
                    bad, "嗯嗯", "dating", history=[], transition_changed=True
                )
                self.assertTrue(
                    "low_energy_question" in violations or "low_energy_greeting_echo" in violations
                )
        for good in ("我在呢，先好好歇着。", "那就先慢慢缓着，不急。"):
            with self.subTest(good=good):
                violations = find_response_violations(
                    good, "还好吧", "dating", history=[], transition_changed=True
                )
                self.assertNotIn("low_energy_question", violations)
                self.assertNotIn("low_energy_greeting_echo", violations)

    def test_missing_name_or_intimacy_never_flagged_regardless_of_history(self):
        """不再按轮次强查称呼/亲昵：历史再冷也不判违规，也不会触发重写。"""
        history = [assistant("我喜欢你。")] + [assistant("那就慢慢来。") for _ in range(3)]
        self.assertEqual(
            find_response_violations("那就慢慢来吧。", "今天还好", "dating", history=history),
            [],
        )
        colder = [assistant("那就慢慢来吧。") for _ in range(8)]
        self.assertEqual(
            find_response_violations("知夏，慢慢来就好。", "今天还好", "dating", history=colder),
            [],
        )
        # 刚确认关系的首轮或边界冷却同样不强求亲昵。
        self.assertEqual(
            find_response_violations(
                "我也喜欢你，知夏。", "我喜欢你。", "dating", history=[], transition_changed=True
            ),
            [],
        )
        self.assertEqual(
            find_response_violations("我知道了。", "嗯嗯", "dating", history=[], boundary_cooldown=True),
            [],
        )

    def test_fact_overreach_for_duration_schedule_and_self_action(self):
        text = "你回来了。活动一整天挺耗神的，肯定很累。"
        violations = find_response_violations(
            text, "小星姐，我回来了。", "dating", history=[], transition_changed=True
        )
        self.assertIn("fact_overreach", violations)
        # 用户明确说过的内容可复述，不当成编造。
        grounded = find_response_violations(
            "活动一整天挺耗神的。", "我今天活动忙了一整天。", "dating", history=[]
        )
        self.assertNotIn("fact_overreach", grounded)
        # 提问/确认不是断言。
        asked = find_response_violations(
            "你活动忙了一整天吗？", "小星姐，我回来了。", "dating", history=[], transition_changed=True
        )
        self.assertNotIn("fact_overreach", asked)

        self.assertIn(
            "fact_overreach",
            find_response_violations(
                "我刚吃了白菜猪肉饺子，可好吃了。", "小星姐，晚上好呀", "dating",
                history=[], transition_changed=True,
            ),
        )

    def test_retry_instruction_lists_actionable_chinese_fixes(self):
        text = build_retry_instruction(["low_energy_question", "fact_overreach"])
        self.assertIn("最终回复自检未通过", text)
        self.assertIn("只输出最终回复正文", text)
        self.assertIn("不提问、不反问", text)
        self.assertIn("删去自行添加的时长", text)

    def test_unresolved_style_has_safe_deterministic_repair(self):
        self.assertEqual(
            repair_unresolved_style("要不要喝水？", ["low_energy_question"]),
            "知夏，我在呢。先慢慢缓着，不急。",
        )
        cold = "晚上好呀。今天过得怎么样？"
        repaired_greeting = repair_unresolved_style(cold, ["dating_greeting_cold"])
        self.assertIn("知夏", repaired_greeting)
        self.assertNotIn("今天过得怎么样", repaired_greeting)
        self.assertIn("软", repaired_greeting)
        # 已删除“缺称呼/缺亲昵”的机械补救：旧违规码不再改写正文，称呼由模型自然表达。
        for text, code in (
            ("回来啦，活动还顺利吗？", "dating_address_missing"),
            ("回来啦。", "dating_intimacy_missing"),
        ):
            with self.subTest(code=code):
                self.assertEqual(repair_unresolved_style(text, [code]), text)
        self.assertEqual(
            repair_unresolved_style("要不聊聊？", ["low_energy_question"], variant_seed=1),
            LOW_ENERGY_FALLBACKS[1],
        )
        self.assertEqual(
            repair_unresolved_style("晚上好呀。", ["dating_greeting_cold"], variant_seed=2),
            DATING_GREETING_FALLBACKS[2],
        )
        self.assertGreater(len(LOW_ENERGY_FALLBACKS), 1)
        self.assertGreater(len(DATING_GREETING_FALLBACKS), 1)
        for line in LOW_ENERGY_FALLBACKS:
            self.assertNotIn("？", line)
            self.assertNotIn("?", line)
        fact_floor = repair_unresolved_style(
            "活动一整天挺耗神的吧。", ["fact_overreach"]
        )
        self.assertIn("知夏", fact_floor)
        self.assertNotIn("一整天", fact_floor)
        self.assertNotIn("？", fact_floor)

    def test_fallbacks_skip_recently_used_lines(self):
        # 最近说过的那一句不再复用，从下一个变体开始挑。
        first = LOW_ENERGY_FALLBACKS[0]
        picked = repair_unresolved_style(
            "要不要喝水？", ["low_energy_question"],
            variant_seed=0, recent_texts=[first],
        )
        self.assertNotEqual(picked, first)
        self.assertIn(picked, LOW_ENERGY_FALLBACKS)

        greeting_first = DATING_GREETING_FALLBACKS[0]
        picked_greeting = repair_unresolved_style(
            "晚上好呀。", ["dating_greeting_cold"],
            variant_seed=0, recent_texts=[greeting_first],
        )
        self.assertNotEqual(picked_greeting, greeting_first)
        self.assertIn(picked_greeting, DATING_GREETING_FALLBACKS)

        # 所有变体都刚说过时，仍回退到种子对应的那一句，不会返回空串。
        all_low = list(LOW_ENERGY_FALLBACKS)
        self.assertEqual(
            repair_unresolved_style(
                "要不要喝水？", ["low_energy_question"],
                variant_seed=0, recent_texts=all_low,
            ),
            LOW_ENERGY_FALLBACKS[0],
        )
        self.assertGreaterEqual(len(LOW_ENERGY_FALLBACKS), 6)
        self.assertGreaterEqual(len(DATING_GREETING_FALLBACKS), 6)
        self.assertGreaterEqual(len(FACT_SAFE_FALLBACKS), 2)
        for line in FACT_SAFE_FALLBACKS:
            self.assertNotIn("一整天", line)
            self.assertNotIn("？", line)

    def test_recall_hint_is_appended_as_optional_note(self):
        without = build_turn_response_policy("今天复习有点累", "dating", history=[])
        self.assertNotIn("可以自然想起的事", without)
        hint = "- 你记得知夏之前提过：约定：寒假一起去看电影。如果和现在聊的接得上，可以自然提一句；接不上就放在心里，别为了提而提。"
        policy = build_turn_response_policy(
            "今天复习有点累", "dating", history=[], recall_hint=hint
        )
        self.assertIn("### 可以自然想起的事（可选，推断需确认，安排不代表结果）", policy)
        self.assertIn("寒假一起去看电影", policy)
        self.assertIn("接不上就放在心里", policy)

    def test_handoff_hint_is_appended_as_optional_note(self):
        without = build_turn_response_policy("小星姐，晚上好呀", "dating", history=[])
        self.assertNotIn("上次聊到哪", without)
        hint = (
            "- 上次（昨天）你们聊到：知夏说“我明天要去参加活动”，你回了“活动怎么样，还顺利吗？”。"
            "现在是隔了一段时间后的新一轮，如果接得上，可以像平时一样顺口问一句后来怎么样了。"
        )
        policy = build_turn_response_policy(
            "小星姐，晚上好呀", "dating", history=[], handoff_hint=hint
        )
        self.assertIn("### 上次聊到哪（可选，接得上再提）", policy)
        self.assertIn("我明天要去参加活动", policy)
        self.assertIn("活动怎么样，还顺利吗？", policy)

    def test_fact_boundary_mentions_moment_reference(self):
        policy = build_turn_response_policy("今天复习有点累", "dating", history=[])
        self.assertIn("固定档案、今日生活参考、此刻参考、当前关系进展和对话已有事实", policy)

    def test_greeting_referencing_handoff_topic_is_not_cold(self):
        hint = (
            "- 上次（昨天）你们聊到：知夏说“我明天要去参加活动”，你回了“活动怎么样，还顺利吗？”。"
            "现在是隔了一段时间后的新一轮，如果接得上，可以像平时一样顺口问一句后来怎么样了。"
        )
        reply = "知夏，晚上好呀。今天的活动后来怎么样了？"
        # 没有 handoff 提示时只是普通问候（仍会被判冷）
        self.assertIn(
            "dating_greeting_cold",
            find_response_violations(reply, "小星姐，晚上好呀", "dating", history=[]),
        )
        # 回扣上次聊到的事，就算没有“想你/陪你”等词，也算有对象感
        self.assertEqual(
            find_response_violations(
                reply, "小星姐，晚上好呀", "dating", history=[], handoff_hint=hint
            ),
            [],
        )
        # 完全不相关的话仍然算冷问候
        self.assertIn(
            "dating_greeting_cold",
            find_response_violations(
                "晚上好呀。今天过得怎么样？", "小星姐，晚上好呀", "dating",
                history=[], handoff_hint=hint,
            ),
        )


class ExitIntentPolicyTests(unittest.TestCase):
    def test_exit_intent_priority_refusal_then_ending_then_polite(self):
        # 明确拒绝/独处优先：即使带“去睡了”理由也先按拒绝处理
        self.assertEqual(detect_exit_intent("今天不想聊天，我先去睡了。"), "refusal")
        self.assertEqual(detect_exit_intent("我现在不想聊天"), "refusal")
        self.assertEqual(detect_exit_intent("让我一个人待会儿"), "refusal")
        # 明确结束（带离开理由）
        self.assertEqual(detect_exit_intent("我得去赶作业了，先不聊了"), "ending")
        self.assertEqual(detect_exit_intent("我准备睡觉了"), "ending")
        # 模糊的礼貌退场
        self.assertEqual(detect_exit_intent("那我就不打扰你了"), "polite")
        self.assertEqual(detect_exit_intent("我先走啦"), "polite")
        # 普通消息不误判
        self.assertEqual(detect_exit_intent("今天天气不错"), "")
        self.assertEqual(detect_exit_intent("不想聊这个，换个话题吧"), "")
        # 包含实质内容的时间问题不误判为纯时间查询（此处只验证不是退场）
        self.assertEqual(detect_exit_intent("明天下午三点要去面试，现在几点了？"), "")

    def test_refusal_policy_respects_space_and_skips_intimate_style(self):
        policy = build_turn_response_policy("我现在不想聊天", "dating", history=[])
        self.assertIn("明确表示不想聊或想一个人待会儿", policy)
        self.assertIn("不追问、不施压、不挽留", policy)
        self.assertIn("不说“记得回来找我/别走/有空再来找我”", policy)
        self.assertNotIn("恋人口吻", policy)
        # 拒绝轮不鼓励连发
        self.assertNotIn("想连发时直接换行", policy)

    def test_polite_exit_policy_is_contextual_not_template(self):
        policy = build_turn_response_policy("那我就不打扰你了", "dating", history=[])
        self.assertIn("像是在礼貌收尾或暂时离开", policy)
        self.assertIn("结合上下文和他的语气自然判断", policy)
        self.assertIn("别机械回“不打扰/你去忙吧”", policy)
        self.assertIn("也别强行挽留或要求他回来", policy)

    def test_ending_policy_is_warm_but_no_pressure(self):
        policy = build_turn_response_policy("我得去赶作业了，先不聊了", "dating", history=[])
        self.assertIn("道别或明确要结束对话", policy)
        self.assertIn("不挽留、不追问、不新开话题", policy)
        self.assertIn("不说“记得回来找我/有空再来找我”这类施压的话", policy)

    def test_recent_flat_replies_adds_warmth_nudge(self):
        flat_history = [assistant("嗯，知道就好。"), assistant("那就这么定了。")]
        policy = build_turn_response_policy("今天吃什么好呢", "dating", history=flat_history)
        self.assertIn("最近几轮你的回复有点太短太干了", policy)
        self.assertIn("别只做最低限度接话", policy)
        warm_history = [
            assistant("知夏，辛苦啦。先别想别的，过来靠一会儿，我在这儿呢。"),
            assistant("怎么突然这么客气呀，跟我还这么见外。"),
        ]
        self.assertNotIn(
            "最近几轮你的回复有点太短太干了",
            build_turn_response_policy("今天吃什么好呢", "dating", history=warm_history),
        )
        # 低能量/道别轮不叠加这条提醒
        self.assertNotIn(
            "最近几轮你的回复有点太短太干了",
            build_turn_response_policy("嗯嗯", "dating", history=flat_history),
        )


class GreetingPrefixTests(unittest.TestCase):
    def test_extract_greeting_word(self):
        cases = {
            "晚上好": "晚上好",
            "小星姐，晚上好啊": "晚上好",
            "小星姐，中午好": "中午好",
            "早安": "早安",
            "早上好呀": "早上好",
            "hello": "你好",
            "Hi!": "你好",
            "嗨": "你好",
            "哈喽": "你好",
            "在吗": "",
            "晚上好，今天好累": "",
            "今天天气不错": "",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(extract_greeting_word(text), expected)

    def test_build_greeting_prefix(self):
        self.assertEqual(build_greeting_prefix("知夏", "小星姐，晚上好啊"), "知夏，晚上好，")
        self.assertEqual(build_greeting_prefix("林知夏", "早安"), "林知夏，早安，")
        self.assertEqual(build_greeting_prefix("知夏", "hello"), "知夏，你好，")
        self.assertEqual(build_greeting_prefix("知夏", "在吗"), "")
        self.assertEqual(build_greeting_prefix("", "晚上好"), "知夏，晚上好，")

    def test_greeting_prefix_policy_only_asks_for_tail(self):
        policy = build_turn_response_policy(
            "小星姐，晚上好啊", "dating", history=[], greeting_prefix="知夏，晚上好，"
        )
        self.assertIn("知夏在向你问好", policy)
        self.assertIn("本轮开头固定由系统输出“知夏，晚上好，”", policy)
        self.assertIn("只接后面那一句", policy)
        self.assertIn("只输出后半句", policy)
        self.assertIn("不要重复用户名和问好", policy)
        self.assertNotIn("知夏，来啦", policy)
        # 正常时段一致分支：要求不照抄历史，不再提“纠正时间差”
        self.assertIn("不要照抄历史里你上一轮说过的句子", policy)
        self.assertNotIn("不要纠正时间差", policy)

    def test_mismatch_policy_does_not_echo_wrong_greeting(self):
        policy = build_turn_response_policy(
            "小星姐，中午好啊", "dating", history=[],
            greeting_prefix="知夏，", greeting_mismatch=True,
        )
        self.assertIn("他的问好和当前时间对不上", policy)
        self.assertIn("本轮开头固定只输出“知夏，”", policy)
        self.assertIn("不要复读他的错误问好（不要写“中午好”）", policy)
        self.assertIn("不要照抄历史里你上一轮说过的句子", policy)
        self.assertNotIn("本轮开头固定由系统输出“知夏，中午好，”", policy)
        # 前缀只有“知夏，”+ 非空后半句 → 通过恋人问候防冷检查
        self.assertEqual(
            find_response_violations(
                "知夏，都晚上九点半了，你这“中午好”是从哪来的呀？", "中午好", "dating",
                history=[], greeting_prefix="知夏，",
            ),
            [],
        )

    def test_fixed_prefix_with_nonempty_tail_passes_cold_greeting_check(self):
        prefix = "知夏，晚上好，"
        # 后半句有内容即可，不必强行塞“想你/陪你”等词
        self.assertEqual(
            find_response_violations(
                "知夏，晚上好，今天累不累？", "小星姐，晚上好啊", "dating",
                history=[], greeting_prefix=prefix,
            ),
            [],
        )
        # 只有固定前缀/空后半句仍判冷问候
        self.assertIn(
            "dating_greeting_cold",
            find_response_violations(
                "知夏，晚上好，", "小星姐，晚上好啊", "dating",
                history=[], greeting_prefix=prefix,
            ),
        )
        self.assertIn(
            "dating_greeting_cold",
            find_response_violations(
                "知夏，晚上好，嗯嗯。", "小星姐，晚上好啊", "dating",
                history=[], greeting_prefix=prefix,
            ),
        )

    def test_greeting_tail_fallback_by_hour_and_avoids_recent(self):
        self.assertIn("早饭吃了没？", greeting_tail_pool(8))
        self.assertIn("午饭吃了没？", greeting_tail_pool(12))
        self.assertIn("下午忙不忙？", greeting_tail_pool(15))
        self.assertIn("今天累不累？", greeting_tail_pool(20))
        self.assertIn("这么晚还没睡呀？", greeting_tail_pool(2))
        pool = greeting_tail_pool(20)
        picked = pick_greeting_tail_fallback(20, 0, recent_texts=list(pool[:-1]))
        self.assertEqual(picked, pool[-1])


if __name__ == "__main__":
    unittest.main()
