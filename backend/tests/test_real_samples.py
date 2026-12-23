import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from acceptance import real_samples  # noqa: E402
from acceptance.checks import evaluate_checks  # noqa: E402
from acceptance.models import AcceptanceCase  # noqa: E402
from acceptance.real_samples import (  # noqa: E402
    build_real_samples,
    classify_scene,
    load_real_cases,
    mask_sensitive,
)


def _synthetic_histories(path: Path):
    base = 1_800_000_000.0
    messages = [
        {"role": "user", "content": "今天被老师说了，有点难受", "ts": base},
        {"role": "assistant", "content": "被说了心里肯定堵得慌。", "ts": base + 10},
        {"role": "user", "content": "我手机13800138000，邮箱 me@example.com 你看 https://x.cn/a", "ts": base + 20},
        {"role": "assistant", "content": "好。", "ts": base + 30},
        # 超过 30 分钟，不应进入上一条的上下文
        {"role": "user", "content": "今天天气还不错，下午出去走了走", "ts": base + 5000},
        {"role": "assistant", "content": "风舒服的时候，人走着走着心也会松下来。", "ts": base + 5010},
        {"role": "user", "content": "嗯嗯", "ts": base + 5020},
        {"role": "assistant", "content": "嗯，我在。", "ts": base + 5030},
        {"role": "user", "content": "晚上好", "ts": base + 5040},
        {"role": "user", "content": "你觉得我该考研还是工作？", "ts": base + 5050},
        {"role": "user", "content": "我今天把之前一直拖着的那篇课程论文终于写完了，感觉整个人都松了下来，晚上想好好睡一觉。", "ts": base + 5060},
        {"role": "user", "content": "加我微信 wxid_abc12345", "ts": base + 5070},
    ]
    payload = {"version": 1, "users": {"u1": messages}}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return base


class RealSampleMaskingTests(unittest.TestCase):
    def test_mask_sensitive_hides_contacts_and_links(self):
        text = "电话 13800138000，邮箱 a.b@c.com，链接 https://example.com/x，微信 wxid_abc12345"
        masked = mask_sensitive(text)
        for raw in ("13800138000", "a.b@c.com", "https://example.com/x", "wxid_abc12345"):
            self.assertNotIn(raw, masked)
        for placeholder in ("[号码]", "[邮箱]", "[链接]", "微信号[已隐藏]"):
            self.assertIn(placeholder, masked)

    def test_classify_scene_buckets(self):
        self.assertEqual(classify_scene("嗯嗯"), "低能量短回应")
        self.assertEqual(classify_scene("晚安"), "道别")
        self.assertEqual(classify_scene("晚上好"), "寒暄")
        self.assertEqual(classify_scene("今天好难过，有点想哭"), "情绪表达")
        self.assertEqual(classify_scene("你觉得我该怎么办？"), "提问")
        self.assertEqual(classify_scene("今天天气还不错，下午出去走了走，顺便买了杯茶"), "日常陈述")
        self.assertEqual(
            classify_scene("我今天把之前一直拖着的那篇课程论文终于写完了，感觉整个人都松了下来，晚上想好好睡一觉。"),
            "长句叙述",
        )


class RealSampleBuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="xiaoxing-real-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.histories_path = self.tmp / "histories.json"
        self.base = _synthetic_histories(self.histories_path)

    def test_build_is_deterministic_and_splits_dev_holdout(self):
        first = build_real_samples(self.histories_path, user_id="u1", limit=7, seed=42)
        second = build_real_samples(self.histories_path, user_id="u1", limit=7, seed=42)
        self.assertEqual(first, second)
        total = len(first["dev"]) + len(first["holdout"])
        self.assertEqual(total, 7)
        self.assertEqual(len(first["dev"]), 5)      # round(7 * 2/3) = 5
        self.assertEqual(len(first["holdout"]), 2)
        self.assertEqual(len(first["counts"]), len(set(first["counts"].keys())))
        self.assertEqual(sum(first["counts"].values()), 7)

    def test_build_masks_sensitive_data_and_keeps_context(self):
        result = build_real_samples(self.histories_path, user_id="u1", limit=20, seed=42)
        blob = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("13800138000", blob)
        self.assertNotIn("me@example.com", blob)
        self.assertNotIn("wxid_abc12345", blob)
        cases = result["dev"] + result["holdout"]
        ids = [case["id"] for case in cases]
        self.assertEqual(len(ids), len(set(ids)))
        # 找到带上下文前缀的样本（手机那条）：上一条应在 30 分钟内
        masked_case = next(case for case in cases if "[号码]" in case["turns"][0])
        history = masked_case["setup"]["history"]
        self.assertTrue(history)
        self.assertTrue(all(item["age_hours"] < 0.1 for item in history))
        self.assertEqual([item["role"] for item in history][-1], "assistant")
        # 天气那条前面隔着 >30 分钟，不应把“被老师说了”带进来
        weather_case = next((case for case in cases if "天气" in case["turns"][0]), None)
        if weather_case is not None:
            self.assertTrue(all("老师" not in item["content"] for item in weather_case["setup"]["history"]))

    def test_build_returns_empty_when_no_candidates(self):
        empty = self.tmp / "empty.json"
        empty.write_text(json.dumps({"version": 1, "users": {"u1": []}}), encoding="utf-8")
        result = build_real_samples(empty, user_id="u1", limit=10)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["dev"], [])
        self.assertEqual(result["holdout"], [])

    def test_load_real_cases_requires_file_and_returns_cases(self):
        with mock.patch.object(real_samples, "REAL_SAMPLES_FILE", self.tmp / "missing.json"):
            with self.assertRaises(FileNotFoundError):
                load_real_cases("dev")
        result = build_real_samples(self.histories_path, user_id="u1", limit=7, seed=42)
        sample_file = self.tmp / "samples.json"
        sample_file.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(real_samples, "REAL_SAMPLES_FILE", sample_file):
            dev_cases = load_real_cases("dev")
            holdout_cases = load_real_cases("holdout")
        self.assertEqual(len(dev_cases), 5)
        self.assertEqual(len(holdout_cases), 2)
        self.assertTrue(all(isinstance(case, AcceptanceCase) for case in dev_cases))
        self.assertTrue(all(case.setup.get("history") is not None for case in dev_cases))


class NewCheckTypesTests(unittest.TestCase):
    def test_cooldown_and_summary_checks(self):
        case = AcceptanceCase(
            id="c", category="t", title="t", turns=("hi",),
            checks={"cooldown_after": True, "summary_present": True},
        )
        ok = evaluate_checks(case, ["嗯。"], cooldown_after=True, summary_present=True)
        self.assertTrue(all(item["passed"] for item in ok))
        bad = evaluate_checks(case, ["嗯。"], cooldown_after=False, summary_present=False)
        failed = {item["name"] for item in bad if not item["passed"]}
        self.assertEqual(failed, {"cooldown_after", "summary_present"})


if __name__ == "__main__":
    unittest.main()
