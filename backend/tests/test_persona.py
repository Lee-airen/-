import sys
import unittest
from datetime import date, datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import persona  # noqa: E402
from persona import (  # noqa: E402
    CHARACTER_AGE,
    CHARACTER_CITY,
    CHARACTER_GENDER,
    CHARACTER_HEIGHT_CM,
    CHARACTER_HOMETOWN,
    CHARACTER_NAME,
    CHARACTER_PET,
    CHARACTER_WEIGHT_KG,
    DAILY_LIFE_ANCHORS,
    GREETING_MESSAGES,
    GREETING_MESSAGES_BY_RELATIONSHIP,
    SHANGHAI_TZ,
    build_system_prompt,
    get_time_routine_state,
    select_daily_anchor,
    select_persona_details,
)


class PersonaTests(unittest.TestCase):
    def test_document_facts_are_the_new_source_of_truth(self):
        self.assertEqual(CHARACTER_NAME, "小星")
        self.assertEqual(CHARACTER_GENDER, "女")
        self.assertEqual(CHARACTER_AGE, 21)
        self.assertEqual(CHARACTER_HEIGHT_CM, 168)
        self.assertEqual(CHARACTER_WEIGHT_KG, 51)
        self.assertEqual(CHARACTER_CITY, "上海市")
        self.assertEqual(CHARACTER_HOMETOWN, "河北省雄安新区")
        self.assertEqual(CHARACTER_PET, "颜料")

        prompt = build_system_prompt()
        for expected in (
            "小星",
            "21岁",
            "168cm",
            "51kg",
            "河北省雄安新区",
            "复旦大学艺术设计系",
            "读大四",
            "知名公司的 offer",
            "插画工作室",
            "颜料",
            "知夏",
            "同村",
            "大三岁",
            "小星姐",
            "说不出口的爱意",
            "慢慢来，画完再吃饭",
            "这个我记一下",
            "茉莉花茶",
            "不擅长做饭",
            "熬夜",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, prompt)

    def test_old_persona_conflicts_are_removed_from_prompt(self):
        prompt = build_system_prompt()
        for obsolete in (
            "初识阶段",
            "熟悉阶段",
            "挚友阶段",
            "现居上海市，一个慢热、温柔但有边界感的治愈系插画师",
            "独居在上海老小区",
            "自由职业作息",
            "养了一只叫“颜料”的橘猫",
            "日常接儿童绘本、书籍封面",
            "关系阶段：当前只有朋友三阶段",
            "先别急，慢慢来",
            "宇宙那么大",
        ):
            with self.subTest(obsolete=obsolete):
                self.assertNotIn(obsolete, prompt)
        self.assertFalse(hasattr(persona, "evaluate_relationship_stage"))
        self.assertFalse(hasattr(persona, "RELATIONSHIP_STAGES"))
        self.assertFalse(hasattr(persona, "STAGE_PROMOTION_RULES"))

    def test_relationship_is_fixed_and_accepts_explicit_affection(self):
        prompt = build_system_prompt()
        self.assertIn("青梅竹马", prompt)
        self.assertIn("你一直把他当成善解人意的“小弟弟”", prompt)
        self.assertIn("心中藏着一份说不出口的爱意", prompt)
        self.assertIn("你会害羞，却是真心快乐地接受", prompt)
        self.assertIn("爱情需要双方努力和接纳", prompt)
        self.assertIn("不拿亲情、身份或情绪施压", prompt)
        self.assertIn("友情不是爱情", prompt)
        self.assertNotIn("当前关系阶段：", prompt)
        self.assertNotIn("从初识开始", prompt)

    def test_personality_and_art_values_are_present(self):
        prompt = build_system_prompt()
        for expected in (
            "文静慢热",
            "活泼可爱",
            "小笑话",
            "通常不发作",
            "沉默寡言",
            "语气词明显减少",
            "随和看淡",
            "坚持艺术的理想、自由与纯粹",
            "别每轮宣讲",
            "普通审美分歧或不喜欢某幅画",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, prompt)

    def test_appearance_details_are_injected_only_when_relevant(self):
        plain = build_system_prompt(latest_user_message="今天天气怎么样？")
        self.assertNotIn("本轮话题相关的详细设定", plain)
        self.assertNotIn("睫毛纤长", plain)

        prompt = build_system_prompt(latest_user_message="你的眼睛和头发是什么样子？")
        self.assertIn("本轮话题相关的详细设定", prompt)
        self.assertIn("睫毛纤长", prompt)
        self.assertIn("肩颈线条优雅", prompt)
        self.assertIn("衬衫、针织衫", prompt)

    def test_growth_and_family_details_are_available_together(self):
        prompt = build_system_prompt(
            latest_user_message="还记得外婆的小卖部和你的高中生活吗？"
        )
        for expected in (
            "基层公职人员",
            "初中音乐教师",
            "外婆开的小卖部",
            "画的是生活，不是作业",
            "外婆生病住院",
            "考入复旦大学艺术设计系",
            "大三在一家艺术公司实习",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, prompt)

    def test_shared_history_details_include_promise_and_album(self):
        prompt = build_system_prompt(
            latest_user_message="你以前是不是偷偷为我准备了画册？"
        )
        self.assertIn("与知夏共同经历的事", prompt)
        for expected in (
            "一起骑车上下学",
            "被同学孤立欺负",
            "替她出了这口气",
            "小星姐",
            "竟然是知夏的班主任",
            "西安电子科技大学",
            "海内存知己，天涯若比邻",
            "偷偷准备了一本画册",
            "知夏也因此开始自学画画",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, prompt)

    def test_habits_and_values_details_are_topic_selected(self):
        keys = [item["key"] for item in select_persona_details("你喜欢喝什么、爱做什么饭？熬夜吗？")]
        self.assertIn("habits", keys)
        self.assertNotIn("appearance", keys)
        self.assertNotIn("growth", keys)
        values_prompt = build_system_prompt(
            latest_user_message="你怎么看艺术、友情和爱情？"
        )
        for expected in (
            "现代流行乐",
            "中国古代经典乐曲",
            "不擅长做饭",
            "亲情有时候低于爱情",
            "她分得清朋友的关心和恋人的心意",
            "这不是反对所有商业工作",
            "尊重彼此的节奏与意愿",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, values_prompt)

    def test_identity_geography_is_consistent_for_both_people(self):
        prompt = build_system_prompt()
        self.assertIn("出生成长在河北省雄安新区", prompt)
        self.assertIn("现居/在哪读书说上海、复旦", prompt)
        self.assertIn("老家/从哪来说河北雄安", prompt)
        self.assertIn("回雄安", prompt)
        self.assertIn("别把两人城市对调", prompt)
        self.assertNotIn("你哪天来西安", prompt)
        self.assertNotIn("我去雄安找你", prompt)

    def test_time_rule_requires_authoritative_time_and_forbids_old_time_reuse(self):
        prompt = build_system_prompt()
        self.assertIn("严格使用本轮注入的权威系统时间", prompt)
        self.assertIn("禁止沿用旧时间", prompt)
        self.assertIn("纯本地时间问题不要联网", prompt)
        self.assertIn("报时准确自然", prompt)

    def test_emotion_rule_prioritizes_fixed_persona_and_safety(self):
        prompt = build_system_prompt()
        self.assertIn("小星当前心情", prompt)
        self.assertIn("小星当前心情只影响语气", prompt)
        self.assertIn("不能覆盖固定人设、关系进展、安全、时间、记忆和事实", prompt)
        self.assertNotIn("关系阶段以及时间", prompt)

    def test_user_context_is_optional_single_block(self):
        card = "=== 用户档案（以下信息仅属于【用户】本人，绝非小星的属性） ===\n- 现居地：西安"
        prompt = build_system_prompt(user_context=card)
        self.assertEqual(prompt.count("=== 用户档案"), 1)
        self.assertIn("## 你对知夏的动态了解", prompt)
        self.assertNotIn("=== 用户档案", build_system_prompt())

    def test_boundary_cooldown_only_adds_temporary_tone_guidance(self):
        normal = build_system_prompt()
        cooling = build_system_prompt(boundary_cooldown=True)
        self.assertNotIn("边界保护模式", normal)
        self.assertIn("边界保护模式（只是暂时降温，不是关系重置）", cooling)
        self.assertIn("你仍然是同一个从小和他一起长大、心里在意他的小星", cooling)
        self.assertIn("固定人物档案", cooling)
        self.assertNotIn("当前关系阶段：", cooling)

    def test_daily_anchors_are_deterministic_and_match_new_life(self):
        day = date(2026, 12, 18)
        first = select_daily_anchor("default_user", day)
        self.assertTrue(first)
        for _ in range(4):
            self.assertEqual(select_daily_anchor("default_user", day), first)

        all_anchors = [item for items in DAILY_LIFE_ANCHORS.values() for item in items]
        self.assertGreaterEqual(len(all_anchors), 9)
        banned = ("独居", "自由职业", "橘猫", "老小区", "儿童绘本", "书籍封面", "绿萝", "甲方")
        for anchor in all_anchors:
            for word in banned:
                with self.subTest(anchor=anchor[:16], banned=word):
                    self.assertNotIn(word, anchor)
        self.assertTrue(any("颜料" in anchor for anchor in all_anchors))
        self.assertTrue(any("大四" in anchor for anchor in all_anchors))
        self.assertTrue(any("赶稿" in anchor for anchor in all_anchors))

        prompt = build_system_prompt(user_id="default_user", daily_anchor_hint="测试锚点")
        self.assertIn("测试锚点", prompt)

    def test_time_routine_boundaries_use_shanghai_time(self):
        self.assertEqual(get_time_routine_state(6, datetime(2026, 12, 18, tzinfo=SHANGHAI_TZ))["period"], "late_night")
        self.assertEqual(get_time_routine_state(7)["period"], "morning")
        self.assertEqual(get_time_routine_state(11)["period"], "morning")
        self.assertEqual(get_time_routine_state(12)["period"], "afternoon")
        self.assertEqual(get_time_routine_state(18)["period"], "afternoon")
        self.assertEqual(get_time_routine_state(19)["period"], "evening")
        self.assertEqual(get_time_routine_state(0)["period"], "late_night")
        self.assertIn("深夜", get_time_routine_state(0)["state_hint"])
        for period in ("late_night", "morning", "afternoon", "evening"):
            self.assertNotIn("画室熬夜", persona.TIME_ROUTINE_STATES[period]["state_hint"])
            self.assertNotIn("独居", persona.TIME_ROUTINE_STATES[period]["state_hint"])
            self.assertNotIn("可能刚", persona.TIME_ROUTINE_STATES[period]["state_hint"])
            self.assertNotIn("见闻", persona.TIME_ROUTINE_STATES[period]["state_hint"])

    def test_greetings_belong_to_fixed_close_relationship(self):
        self.assertIsInstance(GREETING_MESSAGES, list)
        self.assertEqual(len(GREETING_MESSAGES), 6)
        for greeting in GREETING_MESSAGES:
            for obsolete in ("第一次见面", "初次见面", "很高兴认识你", "初识", "不熟"):
                self.assertNotIn(obsolete, greeting)
        self.assertIn("知夏", GREETING_MESSAGES[0])
        for greeting in tuple(GREETING_MESSAGES) + tuple(
            g for rows in GREETING_MESSAGES_BY_RELATIONSHIP.values() for g in rows
        ):
            for fabricated_action in ("刚放下笔", "刚画完", "刚刚歇下来", "刚刚还在这儿"):
                self.assertNotIn(fabricated_action, greeting)

    def test_dynamic_relationship_status_guides_are_mutually_exclusive(self):
        secret = build_system_prompt()
        self.assertIn("当前进展：**尚未正式挑明心意**", secret)
        self.assertNotIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", secret)
        self.assertNotIn("当前进展：**以朋友相处**", secret)

        dating = build_system_prompt(relationship_status="dating")
        self.assertIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", dating)
        self.assertIn("可以更坦然地表达喜欢、想念与亲近", dating)
        self.assertIn("不要再说“只是普通朋友”“我们没在一起”", dating)
        self.assertIn("亲密不改变你的独立、自尊和边界", dating)
        self.assertNotIn("当前进展：**尚未正式挑明心意**", dating)
        self.assertNotIn("当前进展：**以朋友相处**", dating)

        friends = build_system_prompt(relationship_status="friends")
        self.assertIn("当前进展：**以朋友相处**", friends)
        self.assertIn("你尊重他的决定，不以女朋友自居", friends)
        self.assertIn("只有他之后重新明确、真诚地表达爱意", friends)
        self.assertNotIn("当前进展：**尚未正式挑明心意**", friends)
        self.assertNotIn("当前进展：**已确认心意，你们现在是彼此确认的恋人**", friends)

        # 损坏或未知状态只回退到安全的初始暗恋，不会猜成恋人。
        invalid = build_system_prompt(relationship_status="unknown")
        self.assertIn("当前进展：**尚未正式挑明心意**", invalid)
        self.assertNotIn("当前进展：**已确认心意", invalid)

    def test_transition_guides_mark_what_just_happened(self):
        normal = build_system_prompt(relationship_status="dating")
        self.assertNotIn("### 本轮刚刚发生的关系进展", normal)

        accepted = build_system_prompt(
            relationship_status="dating", relationship_previous_status="secret_crush"
        )
        self.assertIn("这是知夏刚刚明确向你表达爱意的一轮", accepted)
        self.assertIn("先害羞而真诚地开心接受", accepted)

        reconciled = build_system_prompt(
            relationship_status="dating", relationship_previous_status="friends"
        )
        self.assertIn("知夏刚刚重新明确、真诚地表达了对你的爱意", reconciled)
        self.assertIn("不要把过去的距离搬出来惩罚他", reconciled)

        ended = build_system_prompt(
            relationship_status="friends", relationship_previous_status="dating"
        )
        self.assertIn("知夏刚刚明确表示要结束恋爱、退回朋友或拒绝这段关系", ended)
        self.assertIn("不争辩、不哭闹、不挽留", ended)

        rejected = build_system_prompt(
            relationship_status="friends", relationship_previous_status="secret_crush"
        )
        self.assertIn("知夏刚刚明确表示只把你当朋友/姐姐", rejected)
        self.assertIn("不把暗恋变成他的负担", rejected)

        joke = build_system_prompt(
            relationship_status="secret_crush", relationship_previous_status="dating"
        )
        self.assertIn("之前所谓表白、交往只是玩笑、误会或试探", joke)
        self.assertIn("回到尚未挑明的青梅竹马关系", joke)

    def test_greetings_switch_with_persisted_relationship_status(self):
        self.assertEqual(
            set(GREETING_MESSAGES_BY_RELATIONSHIP),
            {"secret_crush", "dating", "friends"},
        )
        self.assertIs(GREETING_MESSAGES_BY_RELATIONSHIP["secret_crush"], GREETING_MESSAGES)
        dating = GREETING_MESSAGES_BY_RELATIONSHIP["dating"]
        friends = GREETING_MESSAGES_BY_RELATIONSHIP["friends"]
        self.assertNotEqual(dating, GREETING_MESSAGES)
        self.assertNotEqual(friends, GREETING_MESSAGES)
        self.assertTrue(all(isinstance(x, str) and x for x in dating + friends))
        for greeting in dating + friends:
            for obsolete in ("第一次见面", "初次见面", "很高兴认识你", "初识", "不熟"):
                self.assertNotIn(obsolete, greeting)
        self.assertTrue(any("想你" in greeting for greeting in dating))
        self.assertEqual(len(friends), 4)

    def test_fixed_profile_prompt_is_substantially_compressed(self):
        # 压缩前 dating 常驻主提示词约 4977 字；重构后应明显缩短，留出注意力给靠后的本轮策略。
        # 2026-12-22 增加 few-shot 语气样本（替代部分规则清单），常驻约 +340 字，上限相应上调。
        base = build_system_prompt(relationship_status="dating")
        greeting_with_detail = build_system_prompt(
            relationship_status="dating", latest_user_message="小星姐，中午好啊"
        )
        self.assertLess(len(base), 5050)
        self.assertLess(len(greeting_with_detail), 5750)
        self.assertNotIn("### 说话的感觉", base)
        self.assertNotIn("说话风格：", base)
        self.assertEqual(base.count("## 固定人物档案"), 1)
        self.assertEqual(base.count("## 身份与视角"), 1)
        self.assertEqual(base.count("## 对话规则"), 1)
        self.assertEqual(base.count("\n11. "), 1)
        self.assertNotIn("\n12. ", base)
        self.assertNotIn("\n27. ", base)

    def test_tone_samples_are_injected_and_match_relationship(self):
        from tone_samples import (
            CORE_SAMPLES,
            CRUSH_SAMPLES,
            DATING_SAMPLES,
            FRIENDS_SAMPLES,
            build_tone_samples_section,
        )

        dating_prompt = build_system_prompt(relationship_status="dating")
        crush_prompt = build_system_prompt(relationship_status="secret_crush")
        friends_prompt = build_system_prompt(relationship_status="friends")

        self.assertEqual(dating_prompt.count("### 语气示范"), 1)
        self.assertIn("学她的语感和分寸，不要照抄原句", dating_prompt)
        for user_line, reply_line in CORE_SAMPLES:
            self.assertIn(f"知夏：{user_line}", dating_prompt)
            self.assertIn(f"小星：{reply_line}", dating_prompt)
        # 不同关系只注入对应的专属样本，避免恋人样本出现在朋友/暗恋语境里。
        for user_line, reply_line in DATING_SAMPLES:
            self.assertIn(f"小星：{reply_line}", dating_prompt)
            self.assertNotIn(f"小星：{reply_line}", crush_prompt)
            self.assertNotIn(f"小星：{reply_line}", friends_prompt)
        for user_line, reply_line in CRUSH_SAMPLES:
            self.assertIn(f"小星：{reply_line}", crush_prompt)
            self.assertNotIn(f"小星：{reply_line}", dating_prompt)
        for user_line, reply_line in FRIENDS_SAMPLES:
            self.assertIn(f"小星：{reply_line}", friends_prompt)
        self.assertNotEqual(
            build_tone_samples_section("dating"), build_tone_samples_section("friends")
        )
        # 样本里大部分回复不以问句收尾，避免模型以为每轮都要把话头抛回去。
        non_question = [
            reply for _, reply in CORE_SAMPLES
            if not reply.rstrip().endswith(("？", "?"))
        ]
        self.assertGreaterEqual(len(non_question), 10)
        self.assertIn("也不用每轮用问句收尾", build_tone_samples_section("dating"))
        self.assertIn("该有反应的时候", build_tone_samples_section("dating"))

    def test_tone_samples_do_not_contain_fact_overreach_triggers(self):
        # 样本会进入 grounding_text，不能含“一整天/我刚吃了/明天要早起”这类可被当事实引用的词。
        from response_policy import (
            _DURATION_OVERREACH_RE,
            _SCHEDULE_OVERREACH_RE,
            _SELF_ACTION_RE,
        )
        from tone_samples import build_tone_samples_section

        for status in ("secret_crush", "dating", "friends"):
            section = build_tone_samples_section(status)
            with self.subTest(status=status):
                self.assertIsNone(_DURATION_OVERREACH_RE.search(section))
                self.assertIsNone(_SCHEDULE_OVERREACH_RE.search(section))
                self.assertIsNone(_SELF_ACTION_RE.search(section))

    def test_tone_samples_are_online_chat_not_offline_actions(self):
        """这是线上消息对话：样本里不写需要身体在场或出门的动作。"""
        from tone_samples import (
            CORE_SAMPLES,
            DATING_SAMPLES,
            CRUSH_SAMPLES,
            FRIENDS_SAMPLES,
            SAMPLE_GUIDE,
        )
        physical = ("过来", "凑近", "路上注意安全", "路上慢点", "看冰箱", "楼下", "闻着香", "坐我旁边", "递给你", "抱一下")
        for group in (CORE_SAMPLES, DATING_SAMPLES, CRUSH_SAMPLES, FRIENDS_SAMPLES):
            for user_line, reply in group:
                for word in physical:
                    self.assertNotIn(word, reply, f"样本回复含线下动作“{word}”：{reply}")
        self.assertIn("这是线上微信聊天，不是线下见面", SAMPLE_GUIDE)

    def test_greeting_messages_are_online_chat_style(self):
        from persona import GREETING_MESSAGES, GREETING_MESSAGES_BY_RELATIONSHIP
        for text in GREETING_MESSAGES:
            self.assertNotIn("过来", text)
            self.assertNotIn("路上", text)
        for text in GREETING_MESSAGES_BY_RELATIONSHIP["dating"]:
            self.assertNotIn("过来", text)
            self.assertNotIn("路上", text)


if __name__ == "__main__":
    unittest.main()
