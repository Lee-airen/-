"""Replay P3 A/B offline, without copying runtime data or credentials."""
import argparse
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
BASE = "3f96eb52f1714e46a87b54dda20280f1e87d2b6a"
PATCH = ROOT / "acceptance/p3/B.patch"
DIGEST = "9f1061a72d889a3248ccd270a44c47d763598164a405a12f71fd38b5c341d744"


def probe():
    from memory_manager import MemoryManager
    from response_policy import paused_topics, decide_turn

    def user(text):
        return dict(role="user", content=text)

    for text in ("我做完作业了", "我做课程设计", "我做毕业设计", "我的职业是完稿师",
                 "我现在的职业是翻译", "我做平面设计"):
        for source in ("rule", "llm"):
            with tempfile.TemporaryDirectory() as folder:
                db = MemoryManager(folder, False)
                db.store_facts("u", [user("我的工作是钟表师")])
                assert db.get_slot_value("u", "job") == "钟表师"
                if source == "rule":
                    db.store_facts("u", [user(text)])
                else:
                    value = text.split("是")[-1] if "是" in text else text[2:].rstrip("了")
                    db.store_llm_facts("u", [dict(slot="job", value=value)], raw=text)
                print(source, text, MemoryManager(folder, False).get_slot_value("u", "job"))
    for text in ("室友考试过了", "我考试过了", "我们继续聊考试吧", "继续聊社团吧"):
        print(text, paused_topics([user("别提考试了"), user("别提社团了")], text))
    print(decide_turn("写作业碰到问题，帮我看看"))


def replay(candidate=False):
    if not candidate:
        patch = PATCH.read_bytes()
        if hashlib.sha256(patch).hexdigest() != DIGEST:
            raise ValueError("Unexpected P3 baseline patch")
    archive = subprocess.check_output(["git", "archive", "--format=zip", BASE], cwd=ROOT)
    env = dict(os.environ, NODE_PATH=str(ROOT / "frontend/node_modules"), PYTHONUTF8="1", DEEPSEEK_API_KEY="offline-test")
    env.pop("PYTHONPATH", None)
    for version in (("C",) if candidate else ("A", "B")):
        print("=== baseline", version, flush=True)
        with tempfile.TemporaryDirectory() as folder:
            with zipfile.ZipFile(io.BytesIO(archive)) as files:
                files.extractall(folder)
            if version == "C":
                for directory, pattern in (("backend", "*.py"), ("backend", "mobile.html"),
                                           ("frontend", "*.js"), ("backend/tests", "*.py"),
                                           ("backend/acceptance", "*.py"), ("frontend/renderer", "*.js"),
                                           ("frontend/renderer", "*.css"), ("frontend/renderer", "index.html"),
                                           ("frontend/tests", "*.js")):
                    for path in (ROOT / directory).glob(pattern):
                        shutil.copyfile(path, Path(folder) / directory / path.name)
            if version == "B":
                subprocess.run(["git", "apply", "-"], input=patch, cwd=folder, check=True)
            for args in (
                ["-c", "import runpy,sys; runpy.run_path(sys.argv[1])['probe']()", str(Path(__file__).resolve())],
                ["-m", "acceptance.p1_verify"],
                ["-m", "acceptance.p2_report", "compare"],
            ):
                subprocess.run([sys.executable, "-B", *args], cwd=Path(folder)/"backend",
                               env=env, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", action="store_true")
    replay(parser.parse_args().candidate)
