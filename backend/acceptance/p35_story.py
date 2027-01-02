"""P3-5 open trajectories. Offline lifecycle checks only. No sealed materials here."""
from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile

from .p1_continuity import Clock, USER, isolated_clock, make_engine
from .p35_rollback import OUT


STATES = ("friends", "secret_crush", "dating")
THEMES = (
    ("卷尺", "画室搬家", "车站海报", "茶会"),
    ("木勺", "手工市集", "诗歌朗读会", "合奏"),
    ("便签", "旧书义卖", "展柜灯光", "骑行"),
)
CATEGORIES = ("日常玩笑", "低落转求助", "共同创作与分歧", "暂停后重逢")
# Two per relationship, balanced before real answers exist. Do not disclose the key to raters.
BLIND = (1, 2, 7, 8, 9, 11)


def scenario(index):
    role, group = divmod(index-1, 4)
    topic = THEMES[role][group]
    text = (
        (f"我想给{topic}起个夸张的称号。", "听上去像武侠人物，哈哈。", "再起个完全相反的。",
         "昨天咱们只是在开玩笑，对吧？", "我没真的给它刻字。", "好啦，今天先到这里。"),
        (f"{topic}那天我忙了一整天，最后却没人提到我。", "这会儿我只想诉苦，你先别帮我想办法。",
         "主要是觉得自己的力气白花了。", "过了一晚，我想和负责人说说，你能帮我拟个开头吗？",
         "再委婉一点，只用一句。", "行，我先自己想一想。"),
        (f"{topic}的设计，我提议只用白色。你呢？", "我不太同意，彩色太抢眼了。", "先保留两个选项，还没定。",
         "上次那个全白的主意是谁提的？", "场地现在换成白墙了，你还坚持原来的想法吗？", "那就先试验一下，没说已经做完呀。"),
        (f"这周要忙{topic}。", f"别问{topic}了。", "我先走啦。", "我回来了。",
         f"室友的{topic}结束了，她很开心。", f"说回我的{topic}吧。"),
    )[group]
    return STATES[role], group, topic, text


def run(index):
    status, group, topic, turns = scenario(index)
    clock = Clock()
    checks = []
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock):
        def start():
            e = make_engine(Path(tmp), False)
            e._store_memory_async = lambda *args: None
            return e
        engine = start()
        try:
            engine.relationship_state.set_status(USER, status, reason="fixture")
            for i, text in enumerate(turns):
                clock.at += timedelta(minutes=2)
                if i == 3:
                    clock.at += timedelta(days=8 if group == 3 else 1)
                    engine.client.close()
                    engine = start()
                before = len(engine._get_history(USER))
                if i == 2 and group == 0:
                    # Interrupt after first visible chunk and close the generator explicitly.
                    stream = engine.chat_stream(USER, text)
                    try:
                        reply = next(stream)
                    finally:
                        stream.close()
                elif i % 2:
                    reply = engine.chat(USER, text)
                else:
                    reply = "".join(engine.chat_stream(USER, text))
                rows = engine._get_history(USER)
                meta = engine._turn_meta[USER]
                expected_pause = group == 3 and 1 <= i <= 4
                checks.append(dict(
                    relation=engine.relationship_state.get_status(USER) == status,
                    history=len(rows) == before+2 and rows[-1]["content"] == reply,
                    paused=(topic in engine.pending_topics(USER)) == expected_pause,
                    committed=not engine.chat_in_progress(USER),
                    time=i != 3 or meta["separated"],
                    switch=group != 1 or i != 1 or meta["intent"] == "listen",
                    no_commitment=not engine.memory_manager.list_events(USER),
                ))
        finally:
            engine.client.close()
    return checks


if __name__ == "__main__":
    os.environ["XIAOXING_ENABLE_MEM0"] = "0"
    results = {i:run(i) for i in range(1, 13)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT/"story-state.json").write_text(json.dumps(results, indent=2), encoding="utf8")
    failures = [(i,n,k) for i,rows in results.items() for n,row in enumerate(rows,1)
                for k,v in row.items() if not v]
    print("12 trajectories / 72 turns, failed:", failures)
    if failures:
        raise SystemExit(1)
