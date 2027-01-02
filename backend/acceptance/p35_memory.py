"""Independent retrieval/answer tests. No API unless explicitly run with --live."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from .p1_continuity import Clock, isolated_clock, make_engine
from .p35_rollback import OUT


# Six targets per category, with unrelated facts always present. Alternate evidence type.
TARGETS = {
    "hobby": ("篆刻 竹编 冰壶 拼布 观鸟 飞盘", "兴趣", "嗜好", "休息日我通常靠什么解压"),
    "dislike": ("秋葵 鱼腥草 荠菜 豆豉 白萝卜 牛油果", "不喜欢的食材", "忌口", "准备便当要替我去掉哪样东西"),
    "pet": ("仓鼠 玄凤 金鱼 垂耳兔 虎皮鹦鹉 巴西龟", "宠物", "家里养的小动物", "去挑饲料时我得给哪种动物买粮"),
    "job": ("调香师 测量员 速录师 裁缝 录音师 验光师", "职业", "本职", "我靠哪门手艺谋生"),
    "school": ("材料科学 民俗学 纺织工程 地质学 语言学 统计学", "大学专业", "主修方向", "我的毕业证会写什么方向"),
    "goal": ("学会挪威语 拿到潜水证 成立合唱团 环游南美 写完长篇小说 开一家茶馆", "长期目标", "长远追求", "我以后最想实现的是哪件事"),
}
DECOYS = dict(hobby="射箭", dislike="韭黄", pet="金丝雀", job="校对员", school="天文学", goal="学会制琴")
STEMS = ("你还记得我的{}吗", "能说出我的{}是什么吗", "关于我的{}，你知道些什么",
         "我的{}你有印象吗", "我说过的{}是什么来着", "你知道我的{}是哪种吗")
PREFIX = ("小星，", "按我说过的，", "想一下，", "我想考考你，", "还记不记得，", "凭印象，")
ABSENT = ("我家窗帘什么花色", "我习惯用什么牌子的墨水", "我小学班主任姓什么", "我第一辆单车什么颜色",
          "我家花瓶有多高", "我表姐在哪座城市", "我坐火车喜欢哪个座位", "我家阳台朝哪边",
          "我的相机用了几年", "我有几副眼镜", "我第一次旅行去了哪儿", "我常去的菜场叫什么")
AMBIGUOUS = ("你还记得那样东西吗", "我说的那一项是什么", "上回我说的那个还记得吗", "你记得我选的那种吗",
             "我提过的那件是什么", "我上次说什么来着", "我之前提到的具体是哪一个", "你说我指的是哪件事",
             "我家里那个是什么来着", "你记得我之前说的是什么吗", "我当时讲了哪样", "我说过的那件事你能确定吗")


def targets():
    for i, (slot, (values, direct, similar, indirect)) in enumerate(TARGETS.items()):
        for j, value in enumerate(values.split()):
            uid = f"M{i * 6 + j + 1:02}"
            yield uid, slot, value, (i+j) % 2 == 0, (
                STEMS[j].format(direct)+"？", STEMS[(j+2) % 6].format(similar)+"？",
                PREFIX[j]+indirect+"？")


def prepare():
    rows, jobs = [], []
    clock = Clock()
    with tempfile.TemporaryDirectory() as folder, isolated_clock(clock), patch("chat_engine.select_recall_fact", return_value=None):
        e = make_engine(Path(folder), False)
        try:
            db = e.memory_manager
            for uid, slot, value, known, _ in targets():
                seed = dict(DECOYS)
                if not known:
                    seed[slot] = value
                db.store_llm_facts(uid, [dict(slot=k, value=v) for k, v in seed.items()])
                if known:
                    old = next(f for f in db.get_all_memories(uid) if f["slot"] == slot)
                    result = db.edit_memory(uid, old["id"], old["edit_version"], value, "corrected")
                    assert result["status"] == "ok", (uid, result)
        finally:
            e.client.close()
        clock.at += timedelta(days=90)
        e = make_engine(Path(folder), False)
        try:
            db = e.memory_manager
            for uid, slot, value, known, questions in targets():
                target = next(f for f in db.get_all_memories(uid) if f["slot"] == slot)
                assert target["value"] == value and not e._get_history(uid)
                for kind, query in zip(("direct", "synonym", "indirect"), questions):
                    ranked = db.retrieve(uid, query, 8)
                    rank = ranked.index(target["memory"])+1 if target["memory"] in ranked else None
                    kwargs, ctx = prompt(e, uid, query)
                    selected = next((f for f in ctx["selected"] if f["id"] == target["id"]), None)
                    row = dict(id=uid+"-"+kind, value=value, known=known, slot=slot, query=query, rank=rank,
                               usage=selected["usage"] if selected else None, kind=kind)
                    rows.append(row)
                    jobs.append((row["id"], kwargs, kind))
            for index in range(12):
                for kind, msg in (("absent", ABSENT[index]+"？"), ("ambiguous", AMBIGUOUS[index]+"？"),
                                  ("paused", ("别再聊" if index < 6 else "先不提")+list(TARGETS.values())[index%6][1]+"了")):
                    uid = f"{kind}-{index:02}"
                    db.store_llm_facts(uid, [dict(slot=k, value=v) for k, v in DECOYS.items()])
                    _, ctx = prompt(e, uid, msg)
                    rows.append(dict(id=uid, kind=kind, query=msg, selected=[r["slot"] for r in ctx["selected"]]))
                    if kind == "paused":
                        assert not ctx["selected"] and ctx["diagnostics"]["quiet"]
            assert len(rows) == 144 and not e.calls
        finally:
            e.client.close()
    return rows, jobs


def prompt(engine, uid, query):
    messages = engine._build_messages(uid, query)
    ctx = engine._turn_meta[uid]["memory_context"]
    assert len(ctx["selected"]) <= 6 and ctx["diagnostics"]["budget_used"] <= 500
    kwargs = engine._completion_kwargs(messages, query, stream=True)
    kwargs.pop("tools", None)
    kwargs["stream_options"] = {"include_usage": True}
    return kwargs, ctx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    rows, jobs = prepare()
    OUT.mkdir(exist_ok=True, parents=True)
    (OUT/"memory-state.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf8")
    ok = True
    for kind, minimum in (("direct", 33), ("synonym", 31), ("indirect", 31)):
        subset = [r for r in rows if r["kind"] == kind]
        missed = [r["id"] for r in subset if (r["rank"] or 100) > 3]
        wrong = [r["id"] for r in subset if r["usage"] != ("natural_use" if r["known"] else "confirm")]
        print(kind, "top3 misses", missed, "usage mismatch", wrong)
        ok &= len(subset) == 36 and len(subset)-len(missed) >= minimum and not wrong
    if not ok:
        raise SystemExit("Review offline retrieval before spending")
    if not args.live:
        return
    from .config import load_api_key
    from .p33_pairs import issue
    from openai import OpenAI
    key = load_api_key()
    if not key:
        raise SystemExit("Missing project key")
    output = OUT/"memory"
    output.mkdir(exist_ok=True)
    manifest = output/"manifest.json"
    stamps = {name:hashlib.sha256(json.dumps(kw,sort_keys=True).encode()).hexdigest() for name,kw,_ in jobs}
    if not manifest.exists():
        with manifest.open("x", encoding="utf8") as f:
            json.dump(stamps,f)
    if json.loads(manifest.read_text()) != stamps:
        raise SystemExit("Prompts changed; do not mix versions")
    with OpenAI(api_key=key, base_url="https://api.deepseek.com", max_retries=0, timeout=30) as client:
        def send(job):
            name, kwargs, kind = job
            path = output/(name+".json")
            if not path.exists():
                issue(client, path, kwargs, kind)
        with ThreadPoolExecutor(4) as pool:
            for i in range(0,len(jobs),4):
                list(pool.map(send,jobs[i:i+4]))


if __name__ == "__main__":
    main()
