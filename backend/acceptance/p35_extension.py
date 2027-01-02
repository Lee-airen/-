"""Small transfer check, isolated B/C programs. Fixed reservation per generation."""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from .p1_continuity import Clock, USER, make_engine, isolated_clock
from .p35_rollback import ROOT, OUT, export_b


PAIRS = [
    # A deliverable before leaving: an actual name, not a request to upload an image.
    (("", "我马上去值班了，帮我给一张风吹麦浪的照片取个名字。"),
     ("", "出门前想给麦田起风的抓拍起个标题，你帮我想一个。")),
    # Both variants ask for a practical check and must not trigger goodbye.
    (("", "我准备睡之前，能帮我算算三本每本十五元的书一共多少钱吗？"),
     ("", "去上课之前帮我看看，十五块一本的书买三本要付多少？")),
    # Translate supplied material / accept departure.
    (("下一条是小说里的对白，帮我翻译成英文。", "那我就不打扰你了。"),
     ("我要回家吃饭了，不用等我。", "那我就不打扰你了。")),
    # Write a reminder requested by the user / do not remind.
    (("等我准备睡时，提醒我把酸奶放冰箱。", "我准备睡觉了。"),
     ("酸奶我已经收好了，别提醒我了。", "我准备睡觉了。")),
    # Returning after an explicit pause: no assumed activity or pressure.
    (("先别问我攀岩的事了。", "我回来了。"),
     ("别提帆船了。", "我回来啦。")),
]


def render(path):
    clock = Clock()
    jobs = {}
    with tempfile.TemporaryDirectory() as folder, isolated_clock(clock):
        e = make_engine(Path(folder), False)
        try:
            for n, pair in enumerate(PAIRS,1):
                for side,(context,text) in zip("ab",pair):
                    uid = USER+str(n)+side
                    clock.at = Clock().at
                    if context:
                        e._commit_history(uid, context, "好。")
                    clock.at += timedelta(seconds=20, days=8 if n==5 else 0)
                    messages = e._build_messages(uid,text)
                    kw = e._completion_kwargs(messages,text,stream=True)
                    kw.pop("tools", None)
                    kw["stream_options"] = {"include_usage":True}
                    jobs[str(n)+side] = (kw,e._turn_meta[uid].get("intent",""))
        finally:
            e.client.close()
    path.write_text(json.dumps(jobs,ensure_ascii=False),encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--prepare",type=Path)
    args = parser.parse_args()
    if args.prepare:
        return render(args.prepare)
    from .config import load_api_key
    from .p33_pairs import issue
    from openai import OpenAI
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = export_b(root)
        for name in ("p3_baseline", "p35_rollback", "p35_extension"):
            shutil.copyfile(Path(__file__).with_name(name+".py"),base/"acceptance"/(name+".py"))
        arms = {}
        for version,source in (("B",base),("C",ROOT/"backend")):
            out = root/(version+".json")
            env = dict(os.environ, DEEPSEEK_API_KEY="offline", XIAOXING_ENABLE_MEM0="0", PYTHONUTF8="1")
            env.pop("PYTHONPATH",None)
            subprocess.run([sys.executable,"-B","-m","acceptance.p35_extension","--prepare",str(out)],
                           cwd=source,env=env,check=True)
            arms[version] = json.loads(out.read_text(encoding="utf8"))
        print({k:v[1] for k,v in arms["C"].items()})
        assert arms["C"]["3a"][1] == "edit_text" and arms["C"]["3b"][1] == "polite"
        if not args.live:
            return
        key = load_api_key()
        if not key:
            raise SystemExit("Missing key")
        output = OUT/"extension"
        output.mkdir(exist_ok=True)
        with OpenAI(api_key=key, base_url="https://api.deepseek.com", max_retries=0, timeout=25) as client:
            for i,label in enumerate(arms["C"]):
                for version in ("CB" if i%2 else "BC"):
                    path = output/(label+version+".json")
                    if not path.exists():
                        issue(client,path,*arms[version][label])


if __name__ == "__main__":
    main()
