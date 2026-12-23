"""
真实历史采样（本地、只读、脱敏、可复现）。

- 只读取 backend/data/histories.json，不修改真实数据；
- 从真实用户消息中按启发式场景分层抽样，固定随机种子；
- 2/3 开发集（dev）+ 1/3 封存集（holdout）；
- 脱敏：手机号/长数字、邮箱、链接、微信号等替换为占位符；
- 输出只写到本地 acceptance/real/（已 gitignore），命令行只打印统计，不打印原文。
"""

import argparse
import hashlib
import json
import random
import re
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "acceptance"

from response_policy import is_farewell_message, is_greeting_message, is_low_energy_message  # noqa: E402

from .config import ACCEPTANCE_DIR, BACKEND_DIR, SHUFFLE_SEED  # noqa: E402

REAL_DIR = ACCEPTANCE_DIR / "real"
REAL_SAMPLES_FILE = REAL_DIR / "real_samples_v1.json"
DEFAULT_HISTORY_FILE = BACKEND_DIR / "data" / "histories.json"
CONTEXT_MAX_MESSAGES = 4
SESSION_GAP_SECONDS = 30 * 60
MAX_MESSAGE_CHARS = 300

_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_URL_RE = re.compile(r"https?://\S+")
_WECHAT_RE = re.compile(r"(?:微信号?|vx|VX|wx)\s*[:：]?\s*[A-Za-z0-9_-]{4,}", re.IGNORECASE)
_LONG_DIGITS_RE = re.compile(r"\d{5,}")

_EMOTION_WORDS = (
    "难过", "难受", "开心", "高兴", "累", "烦", "焦虑", "想哭", "生气", "委屈", "紧张", "压力",
    "害怕", "失眠", "崩溃", "好烦", "郁闷", "孤独", "想家", "心疼", "失落", "沮丧", "心慌", "撑不住",
)


def mask_sensitive(text: str) -> str:
    """脱敏：替换联系方式与长数字串；不改变语义与语气。"""
    masked = str(text or "")
    masked = _URL_RE.sub("[链接]", masked)
    masked = _EMAIL_RE.sub("[邮箱]", masked)
    masked = _WECHAT_RE.sub("微信号[已隐藏]", masked)
    masked = _LONG_DIGITS_RE.sub("[号码]", masked)
    return masked.strip()


def classify_scene(text: str) -> str:
    """启发式场景分层（只用于抽样平衡，不参与评判）。"""
    content = (text or "").strip()
    if is_low_energy_message(content):
        return "低能量短回应"
    if is_farewell_message(content):
        return "道别"
    if is_greeting_message(content):
        return "寒暄"
    if any(word in content for word in _EMOTION_WORDS):
        return "情绪表达"
    if any(mark in content for mark in ("?", "？", "吗", "怎么", "为什么", "什么", "哪")):
        return "提问"
    if len(content) >= 30:
        return "长句叙述"
    return "日常陈述"


def _context_prefix(messages, index):
    """取当前消息之前、同一连续会话（相邻间隔 ≤30 分钟）内最近几条消息。"""
    current = messages[index]
    current_ts = float(current.get("ts", 0) or 0)
    prefix = []
    cursor_ts = current_ts
    for j in range(index - 1, -1, -1):
        item = messages[j]
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            continue
        ts = float(item.get("ts", 0) or 0)
        if not ts or cursor_ts - ts > SESSION_GAP_SECONDS:
            break
        prefix.append(item)
        cursor_ts = ts
        if len(prefix) >= CONTEXT_MAX_MESSAGES:
            break
    prefix.reverse()
    rows = []
    for item in prefix:
        ts = float(item.get("ts", 0) or 0)
        rows.append({
            "role": item["role"],
            "content": mask_sensitive(item.get("content", "")),
            "age_hours": max(0.001, (current_ts - ts) / 3600.0),
        })
    return rows


def _load_candidates(histories_path: Path, user_id=None):
    data = json.loads(histories_path.read_text(encoding="utf-8"))
    users = data.get("users") if isinstance(data, dict) else None
    if not isinstance(users, dict) or not users:
        return [], ""
    if not user_id:
        user_id = max(users.keys(), key=lambda key: len(users.get(key) or []))
    messages = users.get(user_id) or []
    candidates = []
    seen = set()
    for index, item in enumerate(messages):
        if not isinstance(item, dict) or item.get("role") != "user":
            continue
        raw = str(item.get("content") or "").strip()
        if not raw or len(raw) > MAX_MESSAGE_CHARS:
            continue
        masked = mask_sensitive(raw)
        if not masked or masked in seen:
            continue
        seen.add(masked)
        candidates.append({
            "text": masked,
            "category": classify_scene(masked),
            "history": _context_prefix(messages, index),
        })
    return candidates, user_id


def _stratified_pick(candidates, limit: int, rng: random.Random):
    groups = {}
    for item in candidates:
        groups.setdefault(item["category"], []).append(item)
    for items in groups.values():
        rng.shuffle(items)
    picked = []
    order = sorted(groups.keys(), key=lambda name: (-len(groups[name]), name))
    while len(picked) < limit and any(groups[name] for name in order):
        for name in order:
            if groups[name] and len(picked) < limit:
                picked.append(groups[name].pop())
    return picked


def _to_case(index: int, item: dict) -> dict:
    return {
        "id": f"real_{index:03d}",
        "category": f"真实采样·{item['category']}",
        "title": f"真实历史样本 {index:03d}",
        "suite": "real",
        "turns": [item["text"]],
        "relationship_status": "dating",
        "setup": {"history": item.get("history") or []},
        "checks": {},
        "notes": "来自真实聊天历史（已脱敏）；按当时语境自然回应即可。",
    }


def build_real_samples(
    histories_path=None,
    user_id=None,
    limit: int = 24,
    seed: int = SHUFFLE_SEED,
) -> dict:
    path = Path(histories_path or DEFAULT_HISTORY_FILE)
    candidates, resolved_user = _load_candidates(path, user_id)
    if not candidates:
        return {"version": 1, "count": 0, "dev": [], "holdout": [], "counts": {}}
    rng = random.Random(seed)
    picked = _stratified_pick(candidates, max(1, int(limit)), rng)
    rng.shuffle(picked)
    dev_size = max(1, int(round(len(picked) * 2 / 3)))
    if len(picked) > 1:
        dev_size = min(dev_size, len(picked) - 1)
    dev_items = picked[:dev_size]
    holdout_items = picked[dev_size:]
    dev = [_to_case(i + 1, item) for i, item in enumerate(dev_items)]
    holdout = [
        _to_case(len(dev_items) + i + 1, item)
        for i, item in enumerate(holdout_items)
    ]
    counts = {}
    for item in picked:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    return {
        "version": 1,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": str(path.name),
        "user_id": resolved_user,
        "seed": seed,
        "limit": limit,
        "counts": counts,
        "dev": dev,
        "holdout": holdout,
    }


def load_real_cases(split: str = "dev") -> list:
    """把本地真实采样文件读成 AcceptanceCase 列表（split=dev/holdout）。"""
    from .models import AcceptanceCase

    if not REAL_SAMPLES_FILE.exists():
        raise FileNotFoundError(
            "还没有真实采样文件：先运行 `python -m acceptance.real_samples --build`"
        )
    data = json.loads(REAL_SAMPLES_FILE.read_text(encoding="utf-8"))
    rows = data.get(split) or []
    cases = []
    for row in rows:
        cases.append(AcceptanceCase(
            id=row["id"],
            category=row["category"],
            title=row["title"],
            turns=tuple(row["turns"]),
            suite="real",
            relationship_status=row.get("relationship_status", "dating"),
            setup=row.get("setup") or {},
            checks=row.get("checks") or {},
            notes=row.get("notes", ""),
        ))
    return cases


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="真实历史采样（本地、只读、脱敏）")
    parser.add_argument("--build", action="store_true", help="生成真实采样文件")
    parser.add_argument("--user", default="", help="指定 user_id（默认取消息最多的）")
    parser.add_argument("--limit", type=int, default=24)
    parser.add_argument("--seed", type=int, default=SHUFFLE_SEED)
    parser.add_argument("--source", default="", help="histories.json 路径（默认 backend/data）")
    args = parser.parse_args(argv)
    if not args.build:
        parser.print_help()
        return 0
    result = build_real_samples(
        histories_path=args.source or None,
        user_id=args.user or None,
        limit=args.limit,
        seed=args.seed,
    )
    if not result.get("dev") and not result.get("holdout"):
        print("没有可采样的真实用户消息")
        return 1
    REAL_DIR.mkdir(parents=True, exist_ok=True)
    REAL_SAMPLES_FILE.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    digest = hashlib.sha256(
        json.dumps(result.get("dev", []) + result.get("holdout", []), ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    print(f"已生成：{REAL_SAMPLES_FILE}")
    print(
        f"user={result['user_id']} dev={len(result['dev'])} holdout={len(result['holdout'])} "
        f"seed={result['seed']} samples_hash={digest}"
    )
    print("场景分布：" + "、".join(f"{k}×{v}" for k, v in sorted(result["counts"].items())))
    print("提示：真实文本仅保存在本地 acceptance/real/（已 gitignore），不要入库或外传。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
