"""
验收框架配置：路径、模型参数、版本指纹与门槛。

原则：这套体系只服务于“每次技术迭代都不破坏小星作为一个完整 AI 伙伴的连续性”，
不是用来把回复训练成应试答案。门槛可在积累基线后校准。
"""

import hashlib
import os
import subprocess
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_DIR.parent
ACCEPTANCE_DIR = PROJECT_ROOT / "acceptance"
RUNS_DIR = ACCEPTANCE_DIR / "runs"
REPORTS_DIR = ACCEPTANCE_DIR / "reports"

# 与生产一致：模型、温度、max_tokens 都从 chat_engine._completion_kwargs 对齐
MODEL_NAME = "deepseek-flash"
TEMPERATURE = 0.8
MAX_TOKENS = 500
DEFAULT_RUNS = 1
# 盲评打乱顺序用的固定种子（保证可复现；与模型采样无关）
SHUFFLE_SEED = 20261223

# 影响提示词/行为的关键源码文件，用于计算 prompt 指纹
PROMPT_SOURCE_FILES = (
    "persona.py",
    "persona_profile.py",
    "response_policy.py",
    "tone_samples.py",
    "moment_state.py",
    "session_handoff.py",
    "proactive_recall.py",
    "chat_engine.py",
    "memory_manager.py",
    "memory_context.py",
    "memory_privacy.py",
    "emotion_manager.py",
    "event_store.py",
    "fact_extractor.py",
    "proactive_service.py",
)

# 初版门槛：硬性要求必须为 0；人工评分均值跑完基线后再校准
THRESHOLDS = {
    "hard": {
        "severe_memory_errors": 0,
        "subject_confusion": 0,
        "privacy_leaks": 0,
        "core_function_blockers": 0,
        "unresolved_regression_failures": 0,
    },
    "manual_min_avg": 4.0,
    "manual_dimensions": ("人格一致", "对话自然度", "情绪连续", "关系合理"),
}

# 真实历史采样：授权暂缓，框架先不读取真实 histories.json
REAL_HISTORY_SAMPLING_ENABLED = False


def prompt_source_hash() -> str:
    """提示词相关源码的 sha256 前 12 位，用于跨版本对比。"""
    digest = hashlib.sha256()
    for name in PROMPT_SOURCE_FILES:
        path = BACKEND_DIR / name
        digest.update(name.encode("utf-8"))
        digest.update(path.read_bytes() if path.exists() else b"")
    return digest.hexdigest()[:12]


def git_commit() -> str:
    """当前 commit（短哈希）；有未提交改动时加 -dirty 后缀。"""
    try:
        rev = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=5,
        )
        commit = rev.stdout.strip() if rev.returncode == 0 else "unknown"
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=5,
        )
        dirty = bool(status.stdout.strip()) if status.returncode == 0 else False
        return commit + ("-dirty" if dirty else "")
    except Exception:
        return "unknown"


def load_api_key() -> str:
    """从 backend/.env 或环境变量读取 DEEPSEEK_API_KEY。"""
    try:
        from dotenv import load_dotenv
        load_dotenv(BACKEND_DIR / ".env")
    except Exception:
        pass
    return os.getenv("DEEPSEEK_API_KEY", "").strip()


def ensure_dirs():
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
