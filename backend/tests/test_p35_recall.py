import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import recall_check
from acceptance.p1_continuity import make_engine, USER


class RecallChecks(unittest.TestCase):
    def test_single_candidate_not_misattributed(self):
        cue = ("job", "灯光师", True)
        for bad in ("我记得你是灯光师。", "你之前说的是灯光师，对吧？", "你想当灯光师吗？",
                    "你是灯光师。", "不清楚，你再说一遍？"):
            self.assertTrue(recall_check.violation(cue, bad), bad)
        for good in ("你的职业是灯光师吗？", "灯光师？", "我猜是灯光师，不确定。"):
            self.assertIsNone(recall_check.violation(cue, good), good)
        self.assertEqual("recall_missing", recall_check.violation(
            ("pet", "豹纹守宫", True), "守宫吃的粮？你问买哪种虫吗？"))
        self.assertIsNone(recall_check.violation(("job", "灯光师", False), "你是灯光师。"))

    def test_no_forcing_unasked_details_or_multiple_candidates(self):
        row = dict(value="雪兔", slot="pet", usage="confirm")
        for rows, query in (([row,row], "我养的是什么？"), ([row], "宠物有几只？"),
                            ([row], "我什么时候开始养宠物的？"), ([], "我养了什么？")):
            self.assertIsNone(recall_check.focus_target(rows, {"pet"}, query))

    def test_retry_and_fallback_never_commit_rejected_draft(self):
        for stream in (False, True):
            for recovered in (False, True):
                with tempfile.TemporaryDirectory() as folder:
                    e = make_engine(Path(folder), False)
                    self.addCleanup(e.client.close)
                    e._store_memory_async = lambda *args: None
                    e.memory_manager.store_llm_facts(USER, [dict(slot="job", value="修琴师")])
                    drafts = iter(["你之前说过自己是修琴师。", "是修琴师吗？" if recovered else "你说过是修琴师。"])
                    def generate(**kw):
                        part = SimpleNamespace(content=next(drafts))
                        result = SimpleNamespace(choices=[SimpleNamespace(delta=part, message=part)])
                        return iter([result]) if kw.get("stream") else result
                    with patch.object(e.client.chat.completions, "create", side_effect=generate) as call:
                        msg = "我的职业是什么？"
                        reply = "".join(e.chat_stream(USER, msg)) if stream else e.chat(USER, msg)
                    self.assertEqual(2, call.call_count)
                    self.assertIn("修琴师", reply)
                    self.assertIn("？", reply)
                    self.assertNotIn("说过", reply)
                    self.assertEqual(reply, e._get_history(USER)[-1]["content"])
                    self.assertEqual(not recovered, e._get_history(USER)[-1].get("source") == "fallback")
