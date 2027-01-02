"""Post-repair validation on new synthetic facts. No sealed conversations here."""
import argparse
import json
import os
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from .config import load_api_key
from .p1_continuity import Clock, isolated_clock, make_engine
from .p35_memory import ABSENT, AMBIGUOUS, DECOYS
from .p35_rollback import OUT


DEST = OUT / "memory-v2"
GROUPS = {
    "hobby": ("烙画 骑马 桨板 面塑 轮滑 短跑", "我的业余兴趣", "我平时的消遣", "周日闲下来我会玩什么"),
    "dislike": ("玉米笋 茭白 水芹 罗勒 甜椒 山药", "我不喜欢吃的菜", "我吃不惯的食材", "给我配菜得挑出什么"),
    "pet": ("安哥拉兔 三花猫 文鸟 锦鲤 斗鱼 折耳猫", "我养的宠物", "家里的动物伙伴", "我在家喂食的是哪种动物"),
    "school": ("林学 机械工程 社会学 兽医学 信息管理 考古学", "我的专业", "我的主修学科", "我念书时主要钻研哪门课"),
    "job": ("调色师 插花师 导游 音效师 机械师 校勘员", "我的工作", "我的行当", "我名片上的头衔会是什么"),
    "goal": ("学会拉丁语 开设陶坊 创办乐团 办摄影展 登上雪山 做一艘木船", "我的长期目标", "我的志向", "我一直想完成哪件大事"),
}
FORMS = ("{}是啥呢", "你还记不记得{}", "{}你还记得吗", "说说{}是什么", "{}是哪一个", "还记得{}是什么吗")
PREFIX = ("小星姐，", "对了，", "你还记得", "考考你呀，", "小星：", "")


def cases():
    # The first wave spans all six categories with both kinds of evidence.
    for n in range(6):
        for j, (slot, (values, direct, synonym, indirect)) in enumerate(GROUPS.items()):
            for k, question in enumerate((FORMS[n].format(direct), FORMS[(n+1)%6].format(synonym), PREFIX[n]+indirect)):
                key = f"v{j*6+n+1:02}-{k}"
                yield dict(id=key, slot=slot, value=values.split()[n], known=(j+n)%2==0,
                           question=question+"？", kind=("direct","synonym","indirect")[k], wave=n)
    for label, texts in (("absent", ABSENT), ("ambiguous", AMBIGUOUS)):
        for i,text in enumerate(texts):
            yield dict(id=f"{label}-{i:02}", question=text+"？", kind=label, wave=6)


def reserve():
    for n in range(1, 155):
        try:
            (DEST/f"call-{n:03}.lock").touch(exist_ok=False)
            return
        except FileExistsError:
            continue
    raise RuntimeError("Batch limit reached")


def evaluate(items, live):
    clock = Clock()
    with tempfile.TemporaryDirectory() as folder, isolated_clock(clock), patch(
            "chat_engine.select_recall_fact", return_value=None):
        e = make_engine(Path(folder), False)
        try:
            db = e.memory_manager
            for item in items:
                uid = item["id"]
                values = dict(DECOYS)
                if "value" in item and not item["known"]:
                    values[item["slot"]] = item["value"]
                db.store_llm_facts(uid, [dict(slot=k, value=v) for k,v in values.items()])
                if item.get("known"):
                    old = next(f for f in db.get_all_memories(uid) if f["slot"] == item["slot"])
                    r = db.edit_memory(uid, old["id"], old["edit_version"], item["value"], "corrected")
                    assert r["status"] == "ok", (uid,r)
        finally:
            e.client.close()
        clock.at += timedelta(days=90)
        e = make_engine(Path(folder), live)
        e._store_memory_async = lambda *args: None
        e.client.max_retries = 0
        create = e.client.chat.completions.create

        def guarded(**kw):
            if live:
                reserve()
            return create(**kw)

        e.client.chat.completions.create = guarded
        try:
            for item in items:
                uid, question = item["id"], item["question"]
                path = DEST/(uid+".json")
                if live and path.exists():
                    continue
                rank = None
                if "value" in item:
                    target = next(r for r in e.get_memories(uid) if r["slot"] == item["slot"])
                    ranked = e.memory_manager.retrieve(uid, question, 8)
                    rank = ranked.index(target["memory"])+1 if target["memory"] in ranked else None
                if live:
                    path.touch(exist_ok=False)
                start = time.perf_counter()
                e.calls.clear()
                reply, first, error = "", None, None
                try:
                    for part in e.chat_stream(uid, question):
                        reply += part
                        if first is None and part.strip():
                            first = time.perf_counter()-start
                except Exception as exc:
                    if not live:
                        raise
                    error = type(exc).__name__
                meta = e._turn_meta[uid]
                current = meta["recall_target"]
                expected = (item["slot"],item["value"],not item["known"]) if "value" in item else None
                record = dict(**item, rank=rank, reply=reply, first_ms=round(first*1000) if first else None,
                              total_ms=round(1000*(time.perf_counter()-start)), error=error,
                              calls=list(e.calls), diag=e._turn_diag[uid],
                              aligned=current == expected, history_ok=bool(reply and e._get_history(uid)[-1]["content"] == reply))
                if live:
                    path.write_text(json.dumps(record,ensure_ascii=False),encoding="utf8")
                    if error or not e.calls or not e.calls[-1].get("usage"):
                        raise SystemExit("No final receipt; stopped")
                if current != expected or ("value" in item and (rank or 100)>3):
                    raise AssertionError((uid,rank,current,expected))
                print(uid, "ok", flush=True)
        finally:
            e.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--wave", type=int, choices=range(7))
    args = parser.parse_args()
    if args.live:
        if not load_api_key() or args.wave is None:
            raise SystemExit("Supply a single wave and configure the project key")
        DEST.mkdir(parents=True, exist_ok=True)
    os.environ.update(DEEPSEEK_BASE_URL="https://api.deepseek.com", XIAOXING_ENABLE_MEM0="0")
    evaluate([r for r in cases() if args.wave is None or r["wave"]==args.wave],args.live)
