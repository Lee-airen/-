import copy
import json
import tempfile
import unittest
from pathlib import Path

from memory_context import build_memory_context
from memory_manager import MemoryManager

NOW = 1800000000


def fact(key, value, slot="hobby", **kw):
    return dict(id=key, slot=slot, value=value, updated_at=NOW - 3600,
                source="user_stated", confidence="high") | kw


def select(*facts, query="想起以前的事", **kw):
    return build_memory_context(query, NOW, structured_facts=facts, **kw)


class MemoryContextTests(unittest.TestCase):
    def test_budget_protects_goals_and_open_events(self):
        items = [fact(i+1, f"乐器{i}") for i in range(8)]
        items += [fact("goal", "学摄影", "goal"), fact("deal", "交换明信片", "agreement"),
                  fact("evt", "校庆", "recent_event", status="open")]
        result = select(*items)
        self.assertEqual(len(result["selected"]), 6)
        self.assertTrue({"goal", "deal", "evt"} <= {i["id"] for i in result["selected"]})
        self.assertEqual(len(result["diagnostics"]["cut_items"]), 5)
        self.assertEqual(result["diagnostics"]["budget_used"], len("\n".join(result["grounding_lines"])))

    def test_oversize_skips_whole_fact(self):
        result = select(fact("a", "超长" * 50, "goal"), fact("b", "书法"), budget={"max_chars": 50})
        self.assertEqual([i["id"] for i in result["selected"]], ["b"])
        self.assertEqual(result["diagnostics"]["cut_items"][0]["reason"], "max_chars")

    def test_malformed_and_legacy(self):
        result = select(None, {}, {"slot": []}, {"value": 7}, {"memory": "爱好：园艺"},
                        {"value": "过期", "expires_at": "invalid"})
        self.assertEqual(len(result["selected"]), 1)
        self.assertEqual(result["selected"][0]["usage"], "confirm")
        self.assertIn("来源未知", result["grounding_lines"][0])
        self.assertFalse(select()["selected"])

    def test_suppression_matrix(self):
        items = [fact("a", "注销", status="corrected"), fact("b", "过期", expires_at=NOW),
                 fact("c", "忘记", opt_out=True), fact("d", "低", confidence="low"),
                 fact("e", "验证码"), fact("f", "隐私", sensitivity="sensitive"),
                 fact("g", "已删除"), fact("h", "做饭")]
        result = select(*items, history=[dict(content="昨天说过做饭")], deleted_ids=["g"])
        self.assertFalse(result["selected"])
        self.assertEqual(len(result["suppressed"]), len(items))
        self.assertEqual(result["grounding_lines"], [])

    def test_opt_out_suppresses_all_three_sources(self):
        result = select(fact("a","素描"), query="别聊以前的事",
                        proactive_recall_candidate=fact("b","散步"),session_handoff_candidate="昨天去购物")
        self.assertFalse(result["selected"])
        self.assertFalse(result["handoff_hint"])
        self.assertFalse(result["recall_hint"])

    def test_conflict_and_cross_source_dedup_are_deterministic(self):
        old = fact("a", "译员", "job")
        new = fact("b", "作家", "job", updated_at=NOW)
        snapshot = copy.deepcopy(new)
        result = select(old, new, proactive_recall_candidate=new)
        self.assertEqual(new, snapshot)
        self.assertEqual(result["selected"][0]["sources"], ["structured","recall"])
        self.assertEqual(len(result["grounding_lines"]), 1)
        self.assertNotIn("译员", str(result["grounding_lines"]))
        self.assertEqual(result,select(old, new, proactive_recall_candidate=new))

    def test_inferred_and_stated_are_separate(self):
        result = select(fact("a","翻译","job",source="model_inferred"),fact("b","外语","school"))
        self.assertEqual(len(result["grounding_lines"]),2)
        self.assertTrue(any("模型推断" in line for line in result["grounding_lines"]))
        self.assertFalse(any("翻译" in line and "外语" in line for line in result["grounding_lines"]))

    def test_deleted_candidate_cannot_return_through_recall(self):
        result = select(proactive_recall_candidate=fact("x", "健身", hint="你记得健身"),
                        deleted_ids=["x"], session_handoff_candidate="上次提到过敏")
        self.assertFalse(result["grounding_lines"])

    def test_metadata_archive_and_clear_survive_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = MemoryManager(folder, enable_mem0=False)
            for city,raw in [("厦门","我住在厦门"),("深圳","我搬到深圳了"),("广州","说错了，是广州")]:
                manager.set_single_fact("test","location",city,raw=raw,origin="user_message")
            dbpath = Path(folder) / "memory_facts.json"
            data = json.loads(dbpath.read_text(encoding="utf8"))
            self.assertEqual([r["status"] for r in data["archive"]["test"]],["superseded","corrected"])
            reopened = MemoryManager(folder,enable_mem0=False)
            active = reopened.get_all_memories("test")
            self.assertEqual(len(active),1)
            row = active[0]
            self.assertEqual((row["value"],row["fact_source"],row["memory_type"]),("广州","user_stated","stable_fact"))
            self.assertGreater(row["updated_at"],0)
            reopened.clear_memories("test")
            data = json.loads(dbpath.read_text(encoding="utf8"))
            self.assertNotIn("test",data["archive"])
            self.assertEqual(data["deleted"]["test"][0]["memory_id"],row["id"])
            self.assertFalse(reopened.set_single_fact("test","location","广州"))

    def test_opt_out_for_a_slot_purges_superseded_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = MemoryManager(folder, enable_mem0=False)
            for city in ("宁德", "绍兴"):
                manager.set_single_fact("u", "location", city, raw="我住在" + city)
            manager.forget("u", "忘掉我的地址")
            saved = (Path(folder) / "memory_facts.json").read_text(encoding="utf8")
            self.assertNotIn("宁德", saved)
            self.assertNotIn("绍兴", saved)
            self.assertEqual(manager.get_all_memories("u"), [])
