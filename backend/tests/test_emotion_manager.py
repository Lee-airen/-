import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from emotion_manager import (  # noqa: E402
    EMOTION_CONFIG,
    EmotionManager,
    detect_art_disrespect,
    detect_user_emotion,
)

TZ = timezone(timedelta(hours=8))


def make_temp_dir():
    path = Path(tempfile.gettempdir()) / f"xiaoxing-emotion-{uuid.uuid4().hex}"
    path.mkdir()
    return path


def at(hour=12, minute=0):
    return datetime(2026, 12, 16, hour, minute, tzinfo=TZ)


class EmotionDetectionTests(unittest.TestCase):
    def test_clear_user_emotion_signals(self):
        cases = [
            ("小星，我喜欢你", "affectionate", "affection"),
            ("你真好", "happy", "praise"),
            ("谢谢你", "happy", "praise"),
            ("哈哈", "happy", "humor"),
            ("我很难过", "sad", "distress"),
            ("我不开心", "sad", "distress"),
            ("我有点焦虑", "anxious", "distress"),
            ("我生气了", "angry", "anger"),
            ("你气死我了", "angry", "anger"),
            ("我好累", "tired", "tired"),
            ("我困了", "tired", "tired"),
            ("你开心我就开心", "happy", "happy"),
            ("我很开心", "happy", "happy"),
            ("我特别开心", "happy", "happy"),
        ]
        for text, label, signal in cases:
            with self.subTest(text=text):
                result = detect_user_emotion(text)
                self.assertEqual(result["label"], label)
                self.assertEqual(result["signal"], signal)
                self.assertGreaterEqual(
                    result["confidence"],
                    EMOTION_CONFIG["confidence_min"],
                )

    def test_questions_negations_third_party_and_uncertain_are_neutral(self):
        cases = [
            "我不难过",
            "你难过吗",
            "你开心吗",
            "我朋友很难过",
            "我妈很难过",
            "我不喜欢你",
            "你生气了",
            "我喜欢画画",
            "我可能有点难过",
            "我不知道自己开不开心",
            "我没有生气",
            "我喜欢你吗",
            "我累了吗",
            "你累不累",
            "你开心",
            "他真棒",
        ]
        for text in cases:
            with self.subTest(text=text):
                result = detect_user_emotion(text)
                self.assertEqual(result["label"], "neutral")
                self.assertEqual(result["confidence"], 0.0)

    def test_compound_sentence_prefers_clear_distress(self):
        result = detect_user_emotion("哈哈，我很难过")
        self.assertEqual(result["label"], "sad")
        self.assertEqual(result["signal"], "distress")

    def test_explicit_devaluation_of_art_is_detected_conservatively(self):
        for text in (
            "艺术就是赚钱的工具",
            "艺术不过是为了捞钱",
            "艺术就是用来赚钱的",
            "艺术不过是为了钱",
            "有钱才有艺术",
            "艺术就是垃圾",
        ):
            with self.subTest(text=text):
                self.assertTrue(detect_art_disrespect(text))

        for text in (
            "艺术不是赚钱的工具",
            "我觉得艺术不只是为了赚钱",
            "这幅画我不喜欢",
            "艺术就是赚钱的工具吗？",
            "学艺术有什么用",
            "画画能挣钱吗",
            "艺术能当饭吃吗",
            "艺术值几个钱？",
            "我不觉得艺术就是垃圾",
            "我不同意你的审美，但尊重你的创作",
        ):
            with self.subTest(text=text):
                self.assertFalse(detect_art_disrespect(text))


class EmotionManagerTests(unittest.TestCase):
    def setUp(self):
        self.data_dir = make_temp_dir()
        self.addCleanup(shutil.rmtree, self.data_dir, True)
        self.manager = EmotionManager(data_dir=str(self.data_dir))

    def test_default_emotion_is_calm_without_writing(self):
        meta = self.manager.get_emotion("u1", now=at())
        self.assertEqual(meta["mood"], "calm")
        self.assertEqual(meta["mood_label"], "平静")
        self.assertEqual(meta["intensity_level"], "无")
        self.assertEqual(meta["user_emotion_ref"]["label"], "neutral")
        self.assertFalse((self.data_dir / "emotion_state.json").exists())

    def test_affection_makes_her_shy_but_happy(self):
        meta = self.manager.prepare_turn("u1", "小星，我喜欢你", now=at())
        self.assertEqual(meta["mood"], "shy")
        self.assertEqual(meta["mood_label"], "害羞")
        self.assertEqual(meta["intensity_level"], "略微")
        self.assertEqual(meta["user_emotion_ref"]["label"], "affectionate")
        prompt = self.manager.build_prompt_text(meta)
        self.assertIn("小星当前心情：害羞（略微）", prompt)
        self.assertIn("要真诚地接受他的亲近，不要冷淡推开或否认", prompt)

    def test_distress_moves_mood_to_worried(self):
        meta = self.manager.prepare_turn("u1", "我很难过", now=at())
        self.assertEqual(meta["mood"], "worried")
        self.assertEqual(meta["mood_label"], "担心")
        self.assertEqual(meta["user_emotion_ref"]["label"], "sad")

    def test_art_desecration_makes_her_quietly_upset(self):
        meta = self.manager.prepare_turn("u1", "艺术就是赚钱的工具。", now=at())
        self.assertEqual(meta["mood"], "upset")
        self.assertEqual(meta["mood_label"], "生气")
        prompt = self.manager.build_prompt_text(meta)
        self.assertIn("小星当前心情：生气（略微）", prompt)
        self.assertIn("不会大吵大闹", prompt)
        self.assertIn("语气词明显减少", prompt)
        self.assertIn("更侧重陈述事实", prompt)

    def test_ordinary_art_disagreement_does_not_make_her_upset(self):
        meta = self.manager.prepare_turn("u1", "这幅画我不喜欢，但我尊重你的创作。", now=at())
        self.assertEqual(meta["mood"], "calm")

    def test_same_direction_accumulates_and_caps(self):
        for i in range(8):
            meta = self.manager.prepare_turn("u1", "我喜欢你", now=at())
        self.assertEqual(meta["mood"], "shy")
        self.assertEqual(meta["intensity_level"], "明显")
        self.assertLessEqual(
            self.manager._users["u1"]["intensity"],
            EMOTION_CONFIG["max_intensity"],
        )

    def test_opposite_signal_damps_before_switching(self):
        for _ in range(3):
            self.manager.prepare_turn("u1", "我很难过", now=at())
        meta = self.manager.prepare_turn("u1", "哈哈", now=at())
        self.assertEqual(meta["mood"], "worried")
        self.assertLess(self.manager._users["u1"]["intensity"], 0.45)

        meta = self.manager.prepare_turn("u1", "哈哈", now=at())
        self.assertEqual(meta["mood"], "playful")
        self.assertEqual(meta["mood_label"], "俏皮")

    def test_anger_regulates_back_to_calm(self):
        self.manager.prepare_turn("u1", "我喜欢你", now=at())
        meta = self.manager.prepare_turn("u1", "我生气了", now=at())
        self.assertEqual(meta["mood"], "calm")
        self.assertEqual(meta["user_emotion_ref"]["label"], "angry")

    def test_half_life_decay_and_threshold_reset(self):
        self.manager.prepare_turn("u1", "我喜欢你", now=at())
        self.assertEqual(self.manager.get_emotion("u1", now=at())["mood"], "shy")

        later = at() + timedelta(hours=2)
        # 启动强度 0.20，半衰期 3.5h，2 小时后低于 0.15 阈值。
        self.assertEqual(self.manager.get_emotion("u1", now=later)["mood"], "calm")

    def test_night_long_session_triggers_tired_with_cap(self):
        meta = self.manager.prepare_turn(
            "u1",
            "今天真普通",
            now=at(23, 40),
            session_turns=EMOTION_CONFIG["tired_min_turns"],
        )
        self.assertEqual(meta["mood"], "tired")
        self.assertEqual(meta["mood_label"], "疲惫")

        for _ in range(6):
            meta = self.manager.prepare_turn(
                "u1",
                "今天真普通",
                now=at(23, 40),
                session_turns=EMOTION_CONFIG["tired_min_turns"],
            )
        self.assertEqual(meta["mood"], "tired")
        self.assertLessEqual(
            self.manager._users["u1"]["intensity"],
            EMOTION_CONFIG["tired_max_intensity"],
        )

    def test_night_tired_requires_turn_count_and_is_not_triggered_for_worried(self):
        meta = self.manager.prepare_turn(
            "u1", "今天真普通", now=at(23, 40), session_turns=7
        )
        self.assertEqual(meta["mood"], "calm")

        self.manager.prepare_turn("u1", "我很难过", now=at(23, 40))
        meta = self.manager.prepare_turn(
            "u1",
            "今天真普通",
            now=at(23, 40),
            session_turns=EMOTION_CONFIG["tired_min_turns"],
        )
        self.assertEqual(meta["mood"], "worried")

    def test_reset_clears_mood_and_last_user_emotion(self):
        self.manager.prepare_turn("u1", "我很难过", now=at())
        self.manager.reset("u1", now=at())
        meta = self.manager.get_emotion("u1", now=at())
        self.assertEqual(meta["mood"], "calm")
        self.assertEqual(meta["user_emotion_ref"]["label"], "neutral")

    def test_persists_across_instances(self):
        self.manager.prepare_turn("u1", "我很难过", now=at())
        reopened = EmotionManager(data_dir=str(self.data_dir))
        meta = reopened.get_emotion("u1", now=at())
        self.assertEqual(meta["mood"], "worried")

    def test_corrupt_file_is_backed_up_and_reset(self):
        path = self.data_dir / "emotion_state.json"
        path.write_text("{broken json", encoding="utf-8")
        manager = EmotionManager(data_dir=str(self.data_dir))
        self.assertEqual(manager.get_emotion("u1", now=at())["mood"], "calm")
        self.assertTrue(
            any(p.name.startswith("emotion_state.json.broken.") for p in self.data_dir.iterdir())
        )

    def test_prompt_text_uses_natural_language_not_raw_intensity(self):
        meta = self.manager.prepare_turn("u1", "我很难过", now=at())
        text = self.manager.build_prompt_text(meta)
        self.assertIn("小星当前心情：担心（略微）", text)
        self.assertIn("本轮用户情绪参考：难过", text)
        self.assertNotIn("0.2", text)
        self.assertNotIn("0.15", text)
        self.assertIn("不要用情绪制造愧疚", text)


if __name__ == "__main__":
    unittest.main()
