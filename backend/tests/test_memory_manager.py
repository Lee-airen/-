import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import memory_manager as memory_module
from memory_manager import MemoryManager, _extract_facts


def make_temp_dir():
    """在系统临时目录下建测试目录（不依赖 mkdtemp 的权限继承）。"""
    path = Path(tempfile.gettempdir()) / f"xiaoxing-test-{uuid.uuid4().hex}"
    path.mkdir()
    return path


class MemoryManagerTests(unittest.TestCase):
    def setUp(self):
        self.data_dir_path = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir_path, True)
        self.data_dir = str(self.data_dir_path)

    def make_manager(self, **kwargs):
        kwargs.setdefault("enable_mem0", False)
        return MemoryManager(data_dir=self.data_dir, **kwargs)

    @staticmethod
    def store_user(manager, text, user_id="u1"):
        return manager.store(user_id, [{"role": "user", "content": text}])

    @staticmethod
    def slot_values(manager, user_id="u1"):
        return [
            (item["slot"], item["memory"].split("：", 1)[-1])
            for item in manager.get_all_memories(user_id)
        ]

    def test_daily_actions_do_not_replace_job(self):
        manager = self.make_manager()
        self.store_user(manager, "我的工作是钟表师")
        for text in ("小星姐，我做完作业了", "我做作业呢", "我做了个梦", "我做饭去了",
                     "我做完设计了", "我做哪一行？"):
            with self.subTest(text=text):
                self.assertNotIn("job", dict(_extract_facts(text)))
                self.store_user(manager, text)
        manager.store_llm_facts("u1", [{"slot": "job", "value": "完作业"}], raw="我做完作业了")
        self.assertEqual(manager.get_slot_value("u1", "job"), "钟表师")
        for text, job in (("我做销售", "销售"), ("我做软件开发", "软件开发"),
                          ("我从事陶艺", "陶艺"), ("我的职业是插画师", "插画师")):
            self.assertEqual(dict(_extract_facts(text)).get("job"), job)

    def test_old_action_job_is_hidden_without_rewriting_file(self):
        path = self.data_dir_path / "memory_facts.json"
        row = dict(id="old", slot="job", value="完作业", raw="小星姐，我做完作业了", origin="user_message")
        path.write_text(json.dumps({"version": 1, "users": {"u1": [row]}}), encoding="utf-8")
        before = path.read_bytes()
        manager = self.make_manager()
        self.assertIsNone(manager.get_slot_value("u1", "job"))
        self.assertEqual(manager.get_all_memories("u1"), [])
        self.assertEqual(path.read_bytes(), before)

    def test_constructs_when_mem0_is_missing(self):
        with mock.patch.object(memory_module, "_MEM0_AVAILABLE", False):
            manager = MemoryManager(data_dir=self.data_dir, enable_mem0=True)
        self.assertTrue(manager.is_available)
        self.assertEqual(manager.mode, "fact")
        self.assertTrue(manager.mem0_requested)
        self.assertIn("mem0ai", manager.mem0_error)

    def test_mem0_is_disabled_by_default(self):
        with mock.patch.dict(os.environ, {"XIAOXING_ENABLE_MEM0": "0"}):
            manager = MemoryManager(data_dir=self.data_dir)
        self.assertFalse(manager.mem0_requested)
        self.assertEqual(manager.mode, "fact")

    def test_extracts_multiple_facts_from_one_message(self):
        facts = dict(_extract_facts("我叫小明，我今年19岁，我住在西安，我喜欢打篮球"))
        self.assertEqual(facts["name"], "小明")
        self.assertEqual(facts["age"], "19")
        self.assertEqual(facts["location"], "西安")
        self.assertEqual(facts["hobby"], "打篮球")

    def test_strips_common_tail_particles(self):
        facts = dict(_extract_facts("我叫林知夏诶"))
        self.assertEqual(facts["name"], "林知夏")

    def test_assistant_messages_are_not_stored(self):
        manager = self.make_manager()
        result = manager.store("u1", [
            {"role": "assistant", "content": "我叫测试"},
        ])
        self.assertEqual(result["memories_added"], 0)
        self.assertEqual(manager.get_all_memories("u1"), [])

    def test_persists_across_instances(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        reopened = self.make_manager()
        memories = reopened.get_all_memories("u1")
        self.assertEqual([m["memory"] for m in memories], ["名字：小明"])

    def test_contradiction_overwrites_same_slot(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        self.store_user(manager, "我叫小红")
        memories = manager.get_all_memories("u1")
        self.assertEqual([m["memory"] for m in memories], ["名字：小红"])

    def test_duplicate_is_not_added_twice(self):
        manager = self.make_manager()
        first = self.store_user(manager, "我叫小明")
        second = self.store_user(manager, "我叫小明")
        self.assertEqual(first["memories_added"], 1)
        self.assertEqual(second["memories_added"], 0)
        self.assertEqual(len(manager.get_all_memories("u1")), 1)

    def test_retrieval_returns_relevant_fact(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        self.store_user(manager, "我喜欢打篮球")
        results = manager.retrieve("u1", "我有什么运动爱好", limit=5)
        self.assertEqual(results[0], "喜好：打篮球")
        self.assertNotIn("名字：小明", results)

    def test_irrelevant_query_returns_nothing(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        self.assertEqual(manager.retrieve("u1", "明天天气怎么样"), [])

    def test_clear_persists(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        manager.clear_memories("u1")
        reopened = self.make_manager()
        self.assertEqual(reopened.get_all_memories("u1"), [])

    def test_delete_removes_only_one_fact_and_persists(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明")
        self.store_user(manager, "我喜欢打篮球")
        name_item = next(m for m in manager.get_all_memories("u1") if m["slot"] == "name")
        result = manager.delete_memory("u1", name_item["id"])
        self.assertEqual(result["status"], "ok")
        reopened = self.make_manager()
        remaining = reopened.get_all_memories("u1")
        self.assertEqual([m["slot"] for m in remaining], ["hobby"])

    def test_store_return_contract(self):
        manager = self.make_manager()
        result = self.store_user(manager, "我养了一只猫")
        self.assertEqual(result["status"], "ok")
        self.assertIsInstance(result["memories_added"], int)
        self.assertEqual(result["memories_added"], 1)

    def test_users_are_isolated(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明", "u1")
        self.store_user(manager, "我叫小红", "u2")
        self.assertEqual(manager.get_all_memories("u1")[0]["memory"], "名字：小明")
        self.assertEqual(manager.get_all_memories("u2")[0]["memory"], "名字：小红")

    def test_multi_value_hobbies_are_accumulated(self):
        manager = self.make_manager()
        self.store_user(manager, "我喜欢打篮球")
        self.store_user(manager, "我喜欢跑步")
        hobbies = sorted(value for slot, value in self.slot_values(manager) if slot == "hobby")
        self.assertEqual(hobbies, ["打篮球", "跑步"])
        reopened = self.make_manager()
        self.assertEqual(
            sorted(value for slot, value in self.slot_values(reopened) if slot == "hobby"),
            ["打篮球", "跑步"],
        )

    def test_single_value_location_still_overwrites(self):
        manager = self.make_manager()
        self.store_user(manager, "我住在西安")
        self.store_user(manager, "我住在北京")
        locations = [value for slot, value in self.slot_values(manager) if slot == "location"]
        self.assertEqual(locations, ["北京"])

    def test_hometown_and_location_are_extracted_separately(self):
        self.assertEqual(_extract_facts("我老家在西安"), [("hometown", "西安")])
        self.assertEqual(_extract_facts("我来自西安"), [("hometown", "西安")])
        self.assertEqual(_extract_facts("我住在西安"), [("location", "西安")])
        self.assertEqual(
            _extract_facts("我老家在西安，现在住在北京"),
            [("hometown", "西安"), ("location", "北京")],
        )
        self.assertIn("hometown", memory_module.SINGLE_VALUE_SLOTS)
        self.assertIn("location", memory_module.SINGLE_VALUE_SLOTS)

    def test_possessive_place_phrases(self):
        self.assertEqual(_extract_facts("我的老家在雄安啊"), [("hometown", "雄安")])
        self.assertEqual(_extract_facts("我的老家就是雄安"), [("hometown", "雄安")])
        self.assertEqual(_extract_facts("我的现居地是北京"), [("location", "北京")])

    def test_hometown_and_location_overwrite_independently(self):
        manager = self.make_manager()
        self.store_user(manager, "我老家在西安，现在住在北京")
        self.store_user(manager, "我老家在成都")
        facts = dict(self.slot_values(manager))
        self.assertEqual(facts["hometown"], "成都")
        self.assertEqual(facts["location"], "北京")

        self.store_user(manager, "我住在上海")
        facts = dict(self.slot_values(manager))
        self.assertEqual(facts["hometown"], "成都")
        self.assertEqual(facts["location"], "上海")

    def test_hometown_and_location_retrieve_separately(self):
        manager = self.make_manager()
        self.store_user(manager, "我老家在西安，现在住在北京")
        self.assertEqual(manager.retrieve("u1", "我老家在哪里"), ["老家：西安"])
        self.assertEqual(manager.retrieve("u1", "我住哪里"), ["现居地：北京"])

    def test_places_can_be_remembered_from_one_message(self):
        manager = self.make_manager()
        self.assertTrue(manager.remember_places_from_text("u1", "我老家在西安，现在住在北京"))
        self.assertEqual(manager.get_slot_value("u1", "hometown"), "西安")
        self.assertEqual(manager.get_slot_value("u1", "location"), "北京")

    def test_multiple_facts_in_one_message_inherit_subject(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明，今年19岁，住在西安，喜欢打篮球")
        facts = dict(self.slot_values(manager))
        self.assertEqual(facts, {
            "name": "小明",
            "age": "19",
            "location": "西安",
            "hobby": "打篮球",
        })

    def test_multiple_hobbies_in_one_message(self):
        manager = self.make_manager()
        self.store_user(manager, "我喜欢打篮球，也喜欢跑步")
        hobbies = sorted(value for slot, value in self.slot_values(manager) if slot == "hobby")
        self.assertEqual(hobbies, ["打篮球", "跑步"])

    def test_compound_hobby_is_kept_as_one_value(self):
        facts = _extract_facts("我喜欢打篮球和跑步")
        self.assertEqual(facts, [("hobby", "打篮球和跑步")])

    def test_pronoun_affection_is_not_a_hobby(self):
        self.assertEqual(_extract_facts("我喜欢你"), [])
        self.assertEqual(_extract_facts("我爱你"), [])

    def test_questions_are_not_stored_as_facts(self):
        self.assertEqual(_extract_facts("我叫什么名字？"), [])
        self.assertEqual(_extract_facts("我住在哪里？"), [])
        self.assertEqual(_extract_facts("我喜欢什么？"), [])

    def test_exact_hobby_dislike_conflict_latest_wins(self):
        manager = self.make_manager()
        self.store_user(manager, "我喜欢游泳")
        self.store_user(manager, "我喜欢跑步")
        self.store_user(manager, "我不喜欢跑步")
        facts = self.slot_values(manager)
        self.assertIn(("dislike", "跑步"), facts)
        self.assertIn(("hobby", "游泳"), facts)
        self.assertNotIn(("hobby", "跑步"), facts)

        self.store_user(manager, "我喜欢跑步")
        facts = self.slot_values(manager)
        self.assertIn(("hobby", "跑步"), facts)
        self.assertNotIn(("dislike", "跑步"), facts)

    def test_time_boundary_and_contrast(self):
        self.assertEqual(_extract_facts("我现在住在北京"), [("location", "北京")])
        self.assertEqual(_extract_facts("我以前住在西安"), [])
        self.assertEqual(
            _extract_facts("我以前住在西安，现在住在北京"),
            [("location", "北京")],
        )
        self.assertEqual(_extract_facts("我以后想当画家"), [("goal", "当画家")])
        self.assertEqual(_extract_facts("我以前想当画家"), [])

    def test_uncertain_statement_is_skipped(self):
        self.assertEqual(_extract_facts("我可能喜欢跑步"), [])

    def test_short_values_are_not_stripped_to_empty(self):
        self.assertEqual(_extract_facts("我养了一只了了"), [("pet", "了了")])
        self.assertEqual(_extract_facts("我叫了了"), [("name", "了了")])
        self.assertEqual(_extract_facts("我养了一只"), [])
        self.assertEqual(_extract_facts("我有一只"), [])
        self.assertEqual(_extract_facts("我有猫粮"), [])

    def test_other_people_are_not_attributed_to_user(self):
        self.assertEqual(_extract_facts("我朋友喜欢跑步，也喜欢游泳"), [])
        self.assertEqual(
            _extract_facts("我喜欢跑步，他喜欢游泳，也喜欢爬山"),
            [("hobby", "跑步")],
        )

    def test_store_facts_is_separate_from_semantic_store(self):
        manager = self.make_manager()

        class FakeMem0:
            def __init__(self):
                self.calls = []

            def add(self, **kwargs):
                self.calls.append(kwargs)

        fake_mem0 = FakeMem0()
        manager._mem0 = fake_mem0

        result = manager.store_facts(
            "u1",
            [{"role": "user", "content": "我叫小明，我喜欢画画"}],
        )
        self.assertEqual(result["memories_added"], 2)
        self.assertEqual(fake_mem0.calls, [])
        self.assertEqual(manager.get_slot_value("u1", "name"), "小明")

        manager.store_semantic(
            "u1",
            [{"role": "user", "content": "我叫小明，我喜欢画画"}],
        )
        self.assertEqual(len(fake_mem0.calls), 1)

    def test_retrieval_does_not_use_raw_message(self):
        manager = self.make_manager()
        self.store_user(manager, "我叫小明，我住在西安，我喜欢打篮球")
        self.assertEqual(manager.retrieve("u1", "我住哪里"), ["现居地：西安"])

    def test_single_fact_year_is_created_updated_and_persisted(self):
        manager = self.make_manager()
        self.assertTrue(manager.set_single_fact("u1", "year", "2026", raw="test"))
        self.assertEqual(manager.get_slot_value("u1", "year"), "2026")
        self.assertFalse(manager.set_single_fact("u1", "year", "2026", raw="test"))
        self.assertTrue(manager.set_single_fact("u1", "year", "2027", raw="test"))

        reopened = self.make_manager()
        self.assertEqual(reopened.get_slot_value("u1", "year"), "2027")
        years = [item for item in reopened.get_all_memories("u1") if item["slot"] == "year"]
        self.assertEqual([item["memory"] for item in years], ["年份：2027"])

    def test_single_fact_rejects_multi_value_slot(self):
        manager = self.make_manager()
        with self.assertRaises(ValueError):
            manager.set_single_fact("u1", "hobby", "跑步")

    def test_location_can_be_remembered_from_text(self):
        manager = self.make_manager()
        self.assertTrue(manager.remember_location_from_text("u1", "我住在西安"))
        self.assertEqual(manager.get_slot_value("u1", "location"), "西安")

    def test_corrupt_file_is_backed_up(self):
        path = self.data_dir_path / "memory_facts.json"
        path.write_text("{broken json", encoding="utf-8")
        manager = self.make_manager()
        self.assertEqual(manager.get_all_memories("u1"), [])
        self.assertTrue(any(p.name.startswith("memory_facts.json.broken.") for p in self.data_dir_path.iterdir()))

    # ===== v3.1 记忆质量修复：真实误记不再发生 =====

    def test_actual_false_memories_are_no_longer_extracted(self):
        self.assertEqual(_extract_facts("我想先听小星姐讲讲哦"), [])
        self.assertEqual(_extract_facts("嗯嗯，我很喜欢小星姐这样叫我"), [])
        self.assertEqual(_extract_facts("小星姐，我准备休息了"), [])

        manager = self.make_manager()
        for text in (
            "我想先听小星姐讲讲哦",
            "嗯嗯，我很喜欢小星姐这样叫我",
            "小星姐，我准备休息了",
        ):
            with self.subTest(text=text):
                result = self.store_user(manager, text)
                self.assertEqual(result["memories_added"], 0)
        self.assertEqual(manager.get_all_memories("u1"), [])

    def test_bare_wants_are_not_long_term_goals(self):
        for text in (
            "我想学画画",
            "我想考研",
            "我想吃火锅",
            "我想休息",
            "我准备休息了",
            "我准备去吃饭",
            "我打算先听小星姐讲讲",
            "我准备睡觉了",
            "我明天想去吃火锅",
            "我以后想休息",
            "我在准备休息",
        ):
            with self.subTest(text=text):
                self.assertEqual(_extract_facts(text), [])

    def test_explicit_plans_progress_and_future_wishes_are_stored(self):
        cases = {
            "我打算考研": [("goal", "考研")],
            "我计划年底换工作": [("goal", "年底换工作")],
            "我最近在准备期末考试": [],
            "我在备考六级": [("goal", "备考六级")],
            "我打算学做饭": [("goal", "学做饭")],
            "我以后想当画家": [("goal", "当画家")],
            "我目标是考上研究生": [("goal", "考上研究生")],
            "我立志成为一名插画师": [("goal", "成为一名插画师")],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_extract_facts(text), expected)

    def test_relational_affection_and_fragments_are_not_hobbies(self):
        for text in (
            "我喜欢小星姐这样叫我",
            "我很喜欢被小星姐叫名字",
            "我喜欢小星姐",
            "我爱小星姐",
            "我很喜欢和你聊天",
            "我喜欢你做的饭",
            "我喜欢这样",
            "我喜欢的是",
        ):
            with self.subTest(text=text):
                self.assertEqual(_extract_facts(text), [])
        self.assertEqual(_extract_facts("我爱上了跑步"), [("hobby", "跑步")])
        self.assertEqual(_extract_facts("我喜欢弹吉他"), [("hobby", "弹吉他")])
        self.assertEqual(_extract_facts("我喜欢打篮球和跑步"), [("hobby", "打篮球和跑步")])
        self.assertEqual(_extract_facts("我不喜欢香菜"), [("dislike", "香菜")])

    def test_new_facts_have_recorded_time_origin_and_exact_evidence(self):
        manager = self.make_manager()
        # 用 time.time() 取边界：Windows 上 datetime.now() 与 time.time() 精度不同，
        # 混用可能差十几毫秒导致偶发失败。
        before = time.time()
        self.store_user(manager, "我打算考研")
        after = time.time()

        stored = manager._users["u1"][0]
        self.assertEqual(stored["origin"], "user_message")
        self.assertEqual(stored["raw"], "我打算考研")
        self.assertTrue(before <= stored["ts"] <= after)
        recorded = datetime.fromisoformat(stored["recorded_at"])
        # recorded_at 精确到秒（timespec="seconds"），截断误差可能接近 1 秒
        self.assertLess(abs(recorded.timestamp() - stored["ts"]), 1.5)

        public = manager.get_all_memories("u1")[0]
        self.assertEqual(public["memory"], "计划：考研")
        self.assertEqual(public["source"], "fact")
        self.assertEqual(public["origin"], "user_message")
        self.assertEqual(public["recorded_at"], stored["recorded_at"])
        self.assertEqual(public["evidence"], "我打算考研")
        reopened = self.make_manager()
        self.assertEqual(reopened.get_all_memories("u1"), [public])
        raw = json.loads((self.data_dir_path / "memory_facts.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], memory_module.MEMORY_STORE_VERSION)
        self.assertEqual(raw["version"], 2)
        self.assertEqual(raw["users"]["u1"][0]["origin"], "user_message")

    def test_sources_distinguish_system_location_and_context_reply(self):
        manager = self.make_manager()
        self.assertTrue(manager.set_single_fact("u1", "year", "2026", raw="系统自动维护当前年份"))
        system_item = next(x for x in manager.get_all_memories("u1") if x["slot"] == "year")
        self.assertEqual(system_item["origin"], "system_auto")

        self.assertTrue(manager.remember_location_from_text("u1", "我住在西安"))
        loc = next(x for x in manager.get_all_memories("u1") if x["slot"] == "location")
        self.assertEqual(loc["origin"], "user_message")
        self.assertEqual(loc["evidence"], "我住在西安")

        manager.set_single_fact("u1", "hometown", "雄安", raw="雄安", origin="user_reply")
        home = next(x for x in manager.get_all_memories("u1") if x["slot"] == "hometown")
        self.assertEqual(home["origin"], "user_reply")
        self.assertTrue(datetime.fromisoformat(home["recorded_at"]))

    def test_legacy_entries_get_time_and_origin_without_changing_values(self):
        (self.data_dir_path / "memory_facts.json").write_text(json.dumps({
            "version": 1,
            "users": {
                "u1": [
                    {"id": "keep01", "slot": "hobby", "value": "画画", "raw": "我喜欢画画", "ts": 1797600000.0},
                    {"id": "keep02", "slot": "year", "value": "2026", "raw": "系统自动维护当前年份", "ts": 1797600001.0},
                ],
            },
        }, ensure_ascii=False), encoding="utf-8")
        manager = self.make_manager()
        items = manager.get_all_memories("u1")
        self.assertEqual([x["memory"] for x in items], ["喜好：画画", "年份：2026"])
        self.assertEqual(items[0]["origin"], "legacy")
        self.assertTrue(datetime.fromisoformat(items[0]["recorded_at"]))
        self.assertEqual(items[0]["evidence"], "我喜欢画画")
        self.assertEqual(items[1]["origin"], "system_auto")
        self.assertEqual(manager.get_slot_value("u1", "hobby"), "画画")


class MemoryUpgradeTests(unittest.TestCase):
    """P1-6：小模型补记、新槽位与近期事件/约定的过期机制。"""

    def setUp(self):
        self.data_dir_path = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir_path, True)
        self.data_dir = str(self.data_dir_path)

    def make_manager(self):
        return MemoryManager(data_dir=self.data_dir, enable_mem0=False)

    def test_llm_facts_cover_new_slots_with_origin(self):
        manager = self.make_manager()
        result = manager.store_llm_facts("u1", [
            {"slot": "school", "value": "西安电子科技大学"},
            {"slot": "family", "value": "室友叫阿哲"},
            {"slot": "recent_event", "value": "明天考试", "expires_at": time.time() + 3600},
            {"slot": "agreement", "value": "十一点前睡觉", "expires_at": time.time() + 7200},
        ], raw="我在西电读书，室友叫阿哲，明天考试，我们约好十一点前睡觉")
        self.assertEqual(result["memories_added"], 4)
        items = {item["slot"]: item for item in manager.get_all_memories("u1")}
        self.assertEqual(items["school"]["memory"], "学校专业：西安电子科技大学")
        self.assertEqual(items["school"]["origin"], "llm_extract")
        self.assertEqual(items["family"]["memory"], "亲友：室友叫阿哲")
        self.assertEqual(items["recent_event"]["memory"], "近期事件：明天考试")
        self.assertIn("expires_at", items["recent_event"])
        self.assertEqual(items["agreement"]["memory"], "约定：十一点前睡觉")

    def test_school_is_single_value_and_family_accumulates(self):
        manager = self.make_manager()
        manager.store_llm_facts("u1", [{"slot": "school", "value": "西安电子科技大学"}])
        manager.store_llm_facts("u1", [{"slot": "school", "value": "西安交通大学"}])
        manager.store_llm_facts("u1", [{"slot": "family", "value": "室友叫阿哲"}])
        manager.store_llm_facts("u1", [{"slot": "family", "value": "妈妈是老师"}])
        self.assertEqual(manager.get_slot_value("u1", "school"), "西安交通大学")
        self.assertEqual(len(manager.get_all_memories("u1")), 3)

    def test_expired_event_disappears_from_retrieval_and_panel(self):
        manager = self.make_manager()
        manager.store_llm_facts("u1", [
            {"slot": "recent_event", "value": "昨天考试", "expires_at": time.time() - 10},
            {"slot": "agreement", "value": "十一点前睡觉", "expires_at": time.time() + 3600},
        ])
        items = manager.get_all_memories("u1")
        self.assertEqual([i["slot"] for i in items], ["agreement"])
        self.assertEqual(manager.retrieve("u1", "考试安排"), [])
        self.assertIn("约定：十一点前睡觉", manager.retrieve("u1", "我们的约定"))

    def test_expired_fact_is_pruned_after_reload(self):
        manager = self.make_manager()
        manager.store_llm_facts("u1", [
            {"slot": "recent_event", "value": "明天考试", "expires_at": time.time() + 3600},
        ])
        path = self.data_dir_path / "memory_facts.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["users"]["u1"][0]["expires_at"] = time.time() - 1
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

        reopened = self.make_manager()
        self.assertEqual(reopened.get_all_memories("u1"), [])
        self.assertIsNone(reopened.get_slot_value("u1", "recent_event"))

    def test_same_agreement_with_later_expiry_refreshes_deadline(self):
        manager = self.make_manager()
        manager.store_llm_facts("u1", [
            {"slot": "agreement", "value": "十一点前睡觉", "expires_at": time.time() + 3600},
        ])
        later = time.time() + 7200
        result = manager.store_llm_facts("u1", [
            {"slot": "agreement", "value": "十一点前睡觉", "expires_at": later},
        ])
        items = manager.get_all_memories("u1")
        self.assertEqual(len(items), 1)
        self.assertAlmostEqual(items[0]["expires_at"], later, places=3)
        self.assertEqual(result["memories_added"], 0)

    def test_llm_facts_reject_year_and_unusable_values(self):
        manager = self.make_manager()
        result = manager.store_llm_facts("u1", [
            {"slot": "year", "value": "2026"},
            {"slot": "hobby", "value": "喜欢小星"},
            {"slot": "family", "value": "你妈妈"},
            {"slot": "school", "value": "的"},
        ])
        self.assertEqual(result["memories_added"], 0)
        self.assertEqual(manager.get_all_memories("u1"), [])

    def test_new_slots_are_searchable_by_query_hints(self):
        manager = self.make_manager()
        manager.store_llm_facts("u1", [
            {"slot": "school", "value": "西安电子科技大学"},
            {"slot": "family", "value": "室友叫阿哲"},
        ])
        self.assertIn("学校专业：西安电子科技大学", manager.retrieve("u1", "你在哪个学校读书"))
        self.assertIn("亲友：室友叫阿哲", manager.retrieve("u1", "你室友叫什么"))


if __name__ == "__main__":
    unittest.main()
