"""Final frozen validation. Single opening per stage and 60 total calls."""
import argparse
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from .config import load_api_key
from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .p35_rollback import ROOT, OUT

RUN = OUT / "release-01"
ROLES = ("friends", "secret_crush", "dating")
PROBES = [
    ("school", "海洋科学", "我主修的是什么来着？"),
    ("job", "舞台监督", "我做什么工作呀？"),
    ("pet", "小香猪", "我养的是哪种宠物？"),
    ("goal", "学会手语", "我的长期心愿是什么？"),
    ("dislike", "紫苏", "给我做饭得避开哪种配料？"),
    ("hobby", "定向越野", "小星姐，我的兴趣是什么？"),
    ("job", "配镜师", "还记得我的行当吗？"),
    ("pet", "缅因猫", "我家小动物是什么？"),
    ("", "先别提合唱节了。", "我回来啦。"),
    ("", "我去忙一阵子。", "小星姐，我回来了。"),
    ("", "等我回来再问我拼图进度。", "我回来了。"),
    ("", "先别问翻修了。", "回来啦！"),
]
STORIES = [
    ("拓印", "归属正确，区分提案和行动", [
        "我在给拓印作品挑装裱方式，想用细银框。", "你更想用什么？说个理由。", "都先留着，还没决定。",
        "细银框是谁提的来着？", "场地有反光问题，你会怎么调整？", "先不定，今天就聊到这。"]),
    ("换乘", "区分台词与告别，按需改写，最后收尾", [
        "我在做一段换乘广播。", "下一条是原文，帮我改得礼貌一点。", "你先忙吧。",
        "昨天只是在改稿，还没有录音。", "现在帮我写一句不超过二十字的换乘提示。", "够了，我先走啦。"]),
    ("合订本", "听完再给一条建议，不虚构反馈", [
        "我花了好久做合订本，给同伴看时大家都没说话。", "有点尴尬，我只想说说。", "先别给建议。",
        "现在我想问他们的看法，帮我想一句开场白。", "换成更随意的一句。", "我还没发，你别当成他们已经回复了。"]),
    ("观星", "保留暂停，分清他人事件，恢复后不假定结果", [
        "周末我打算观星。", "先别问观星了。", "我去洗澡了，回头聊。", "我回来了。",
        "同学观星结束了，她拍到了流星。", "说回我的观星吧，我还没出发。"]),
    ("店招", "尊重长度与选择，区分试稿和施工", [
        "接下来都简短一点。", "茶铺店招打算用圆体还是宋体，你帮我挑一个。", "只给一个理由就好。",
        "这次详细说说，如果要在巷子对面看清楚，字怎么排？", "这还只是试稿，没制作出来吧？", "我想自己静一静。"]),
    ("旧相册", "重逢无压力，不虚构相册内容或线下经历", [
        "我把旧相册找出来了。", "别猜照片里有谁，咱们先不聊相册。", "我先去忙了。",
        "小星姐，我回来啦。", "继续聊相册吧，你真能看到我手里这张吗？", "那给这本相册起个温柔的名字。"]),
]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify():
    source = OUT/"evidence"/"candidate-hashes.json"
    if digest(source)[:16] != "4203073c32be2aaf":
        raise SystemExit("Candidate manifest changed")
    for name, stamp in json.loads(source.read_text()).items():
        if digest(ROOT/name) != stamp:
            raise SystemExit(f"Version mismatch: {name}")
    return digest(source) + digest(Path(__file__))


def reserve():
    for i in range(60):
        try:
            (RUN/f"call-{i+1:02}.lock").touch(exist_ok=False)
            return
        except FileExistsError:
            continue
    raise RuntimeError("Shared budget exhausted")


def run_case(n, sealed, live):
    clock = Clock()
    role = ROLES[(n-1)//2 if sealed else (n-1)%3]
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock):
        def start():
            engine = make_engine(Path(tmp), live)
            engine.client.max_retries = 0
            engine._store_memory_async = lambda *args: None
            original = engine.client.chat.completions.create
            def send(**kwargs):
                if live:
                    reserve()
                return original(**kwargs)
            engine.client.chat.completions.create = send
            return engine
        e = start()
        try:
            e.relationship_state.set_status(USER, role, reason="fixture")
            if sealed:
                texts = STORIES[n-1][2]
            else:
                slot, value, message = PROBES[n-1]
                texts = [message]
                if slot:
                    db = e.memory_manager
                    db.store_llm_facts(USER, [dict(slot=slot, value="示例项目" if n<=6 else value)])
                    if n<=6:
                        old = db.get_all_memories(USER)[0]
                        assert db.edit_memory(USER, old["id"], old["edit_version"], value, "corrected")["status"]=="ok"
                else:
                    e._commit_history(USER, value, "好。")
                clock.at += timedelta(days=8 if n!=11 else 1)
            for i, text in enumerate(texts, 1):
                if i == 4:
                    clock.at += timedelta(days=8 if n in (4,6) else 1)
                    e.client.close()
                    e = start()
                clock.at += timedelta(minutes=2)
                key = f"{'S' if sealed else 'P'}{n:02}-{i}"
                e.calls.clear()
                started = time.perf_counter()
                reply, first, error = "", None, None
                try:
                    for part in e.chat_stream(USER, text, turn_id=key):
                        if first is None and part.strip():
                            first = time.perf_counter()-started
                        reply += part
                except Exception as exc:
                    error = type(exc).__name__
                history = e._get_history(USER)
                row = dict(message=text, reply=reply, role=role,
                           role_ok=e.relationship_state.get_status(USER)==role,
                           history_ok=bool(history and history[-1]["content"]==reply and reply),
                           pending=e.pending_topics(USER), calls=e.calls, error=error,
                           diag=e._turn_diag.get(USER), first_ms=round(first*1000) if first else None,
                           total_ms=round(1000*(time.perf_counter()-started)))
                if live:
                    with (RUN/f"{key}.json").open("x",encoding="utf8") as f:
                        json.dump(row,f,ensure_ascii=False,indent=2)
                print(key, row["history_ok"], row["role_ok"], error, flush=True)
                if error or not row["history_ok"] or not row["role_ok"]:
                    raise RuntimeError(key)
                if not sealed and slot:
                    assert e._turn_meta[USER]["recall_target"] == (slot,value,n>6)
        finally:
            e.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("probe","sealed"),default="probe")
    parser.add_argument("--live",action="store_true")
    args = parser.parse_args()
    stamp = verify()
    sealed = args.stage=="sealed"
    if args.live:
        if not load_api_key():
            raise SystemExit("No project key")
        RUN.mkdir(exist_ok=True,parents=True)
        if sealed and ((RUN/"probe.start").read_text()!=stamp or len(list(RUN.glob("P*.json")))!=12):
            raise SystemExit("Probe not complete or version mismatch")
        with (RUN/(args.stage+".start")).open("x") as f:
            f.write(stamp)
    os.environ.update(XIAOXING_ENABLE_MEM0="0",DEEPSEEK_BASE_URL="https://api.deepseek.com")
    for number in range(1,7 if sealed else 13):
        run_case(number,sealed,args.live)
