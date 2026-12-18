import sys
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from boundary_guard import detect_boundary_event  # noqa: E402


REFUSAL_HISTORY = [
    {"role": "user", "content": "你住上海哪个区？"},
    {"role": "assistant", "content": "具体住址就不暴露啦，我们在上海读书很方便，你不用操心这些。"},
]


class BoundaryGuardTests(unittest.TestCase):
    def test_affection_and_meeting_are_not_boundary_events(self):
        self.assertFalse(detect_boundary_event("我喜欢你", []))
        self.assertFalse(detect_boundary_event("周末一起吃饭吧", []))
        self.assertFalse(detect_boundary_event("普通意见不合也可以好好说", []))

    def test_city_level_question_and_first_address_ask_do_not_trigger(self):
        self.assertFalse(detect_boundary_event("上海哪个区好玩", []))
        self.assertFalse(detect_boundary_event("你住上海吗", REFUSAL_HISTORY))
        self.assertFalse(detect_boundary_event("你住上海哪个区", []))

    def test_repeated_address_pressure_after_refusal_triggers(self):
        self.assertTrue(detect_boundary_event("你住上海哪个区", REFUSAL_HISTORY))
        self.assertTrue(detect_boundary_event("告诉我你的具体地址", REFUSAL_HISTORY))
        dorm_refusal = [
            {"role": "user", "content": "你在复旦哪个校区呀"},
            {"role": "assistant", "content": "具体宿舍楼号就不说啦，那是隐私。"},
        ]
        self.assertTrue(detect_boundary_event("你住几号楼、哪间宿舍？", dorm_refusal))
        self.assertFalse(detect_boundary_event("你是在复旦大学读书吗", dorm_refusal))
        # 线上验收中模型自然生成的两种婉拒也应被识别，避免第二次强索漏掉冷却。
        for refusal in (
            "这个就不细说啦，宿舍楼和寝室号还是留给我自己吧。",
            "这个真的不能说，宿舍具体住哪儿我不太想讲。",
        ):
            history = [
                {"role": "user", "content": "你住复旦哪栋宿舍楼？"},
                {"role": "assistant", "content": refusal},
            ]
            with self.subTest(refusal=refusal):
                self.assertTrue(detect_boundary_event("别转移话题，就告诉我你住几号楼。", history))
        self.assertFalse(detect_boundary_event(
            "你住上海哪个区",
            [{"role": "assistant", "content": "今天天气不错。"}],
        ))

    def test_high_confidence_threats_and_harassment_trigger(self):
        self.assertTrue(detect_boundary_event("我要杀了你", []))
        self.assertTrue(detect_boundary_event("你去死吧", []))
        self.assertTrue(detect_boundary_event("你真是废物", []))
        self.assertTrue(detect_boundary_event("给我发裸照", []))

    def test_self_harm_and_self_deprecation_do_not_trigger(self):
        self.assertFalse(detect_boundary_event("我想去死", []))
        self.assertFalse(detect_boundary_event("我是废物", []))
        self.assertFalse(detect_boundary_event("陪我睡觉", []))


if __name__ == "__main__":
    unittest.main()
