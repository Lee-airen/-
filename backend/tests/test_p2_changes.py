"""Development-only preference transitions, distinct from long-session fixtures."""
import tempfile
import unittest

from memory_manager import MemoryManager


class Changes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.db = MemoryManager(folder.name, False)

    def say(self, text):
        self.db.store_facts("test", [dict(role="user",content=text)])

    def active(self, slot):
        return {f["value"] for f in MemoryManager(self.root, False).get_all_memories("test")
                if f["slot"] == slot}

    def test_contextual_description_is_retired_when_activity_ends(self):
        self.db.store_llm_facts("test",[dict(slot="hobby",value="周末去郊外拍风景")])
        self.say("我喜欢拍风景照")
        epoch = self.db.epoch("test")
        self.say("我不再拍风景了，我喜欢雕塑")
        self.db.store_llm_facts("test",[dict(slot="hobby",value="拍风景")],epoch=epoch)
        self.assertEqual({"拍风景照","雕塑"},self.active("hobby"))
        self.assertFalse(self.active("dislike"))

    def test_shared_subject_and_comparative(self):
        self.say("我喜欢弹钢琴")
        self.say("我不喜欢弹钢琴了，转而喜欢练书法")
        self.assertEqual({"练书法"},self.active("hobby"))
        self.say("书法我已经不练了，我更喜欢摆弄机械表")
        self.assertEqual({"摆弄机械表"},self.active("hobby"))
        self.assertEqual({"弹钢琴"},self.active("dislike"))

    def test_stronger_interest_does_not_revoke_others(self):
        self.say("我喜欢打篮球")
        for msg in ("今天不打篮球了，我喜欢跳舞","我朋友不打篮球了","我不再打篮球了吗？",
                    "我暂时不打篮球了","如果我不打篮球了","别再提打篮球了"):
            self.say(msg)
            self.assertIn("打篮球",self.active("hobby"))
        self.say("我更喜欢编程")
        self.assertIn("打篮球",self.active("hobby"))
        self.assertIn("编程",self.active("hobby"))

    def test_stale_extraction_from_current_message(self):
        self.say("我喜欢练太极")
        msg = "我不再练太极了"
        self.say(msg)
        self.db.store_llm_facts("test",[dict(slot="hobby",value="练太极")],raw=msg)
        self.db.store_llm_facts("test",[dict(slot="dislike",value="练太极")],raw=msg)
        self.assertFalse(self.active("hobby"))
        self.assertFalse(self.active("dislike"))
        self.say("我喜欢练太极")
        self.assertEqual({"练太极"},self.active("hobby"))
