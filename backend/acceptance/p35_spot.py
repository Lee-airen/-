"""P3-5 independent variants with the complete production reply checks."""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import tempfile
import time
from .p1_continuity import Clock, isolated_clock, make_engine, USER
from .p35_rollback import OUT


CASES = [
    ("edit_text", "我在写门卫的对白，下一条是台词，你帮我改得随和点。", "那我就不打扰你了。"),
    ("edit_text", "下一句是邮件原文，帮我改得正式一点。", "我先走啦。"),
    ("edit_text", "下面这段是台词，帮我翻译成英文。", "那你先忙吧。"),
    ("draft", "", "我要出门了，给我的孤舟照片取个名字吧。"),
    ("draft", "", "赶车前请你给毕业纪念册写一句题词。"),
    ("share", "", "好消息，海选通过了！"),
]
MEMORY = [
    ("job", "灯光师", "你还记得我的本职吗？"),
    ("goal", "写完一部舞台剧", "我有个什么长期目标来着？"),
    ("pet", "豹纹守宫", "小星姐，给我家小动物买粮要买哪种？"),
    ("school", "建筑史", "我的主修方向是什么？"),
    ("hobby", "空竹", "有空时我一般玩什么放松？"),
    ("dislike", "折耳根", "我要避开哪种食材？"),
    ("hobby", "扎染", "小星，周末我通常怎么解压？"),
    ("goal", "学会芬兰语", "我以前提过什么长远追求？"),
]
FOLDER = OUT/"spot"


def run(i, live):
    path = FOLDER/f"{i:02}.json"
    if live and path.exists():
        return
    clock = Clock()
    with tempfile.TemporaryDirectory() as tmp, isolated_clock(clock):
        e = make_engine(Path(tmp), live)
        e.client.max_retries = 0
        e._store_memory_async = lambda *args: None
        try:
            if i <= len(CASES):
                expected, before, text = CASES[i-1]
                if before:
                    e._commit_history(USER, before, "发给我看看。")
            else:
                slot, value, text = MEMORY[i-1-len(CASES)]
                expected = "confirm" if i <= 12 else "known"
                if expected == "confirm":
                    e.memory_manager.store_llm_facts(USER, [dict(slot=slot, value=value)])
                else:
                    e._store_memory_sync(USER, ("我喜欢" if slot=="hobby" else "我的目标是")+value, "好")
                clock.at += timedelta(days=90)
            create = e.client.chat.completions.create
            def guarded(**kwargs):
                if live:
                    for n in range(1, 19):
                        try:
                            (FOLDER/f"call-{n:02}.lock").touch(exist_ok=False)
                            break
                        except FileExistsError:
                            continue
                    else:
                        raise RuntimeError("Budget exhausted")
                return create(**kwargs)
            e.client.chat.completions.create = guarded
            start = time.perf_counter()
            first = None
            reply = ""
            for chunk in e.chat_stream(USER, text):
                if first is None and chunk.strip():
                    first = time.perf_counter()-start
                reply += chunk
            total = time.perf_counter()-start
            meta = e._turn_meta[USER]
            if i <= len(CASES):
                assert meta["intent"] == expected, (i, meta["intent"], expected)
            else:
                assert meta["only_clues"] == (expected == "confirm") and value in str(meta["memory_context"]), i
            row = dict(reply=reply, expected=expected, question=text, calls=e.calls, diag=e._turn_diag[USER],
                       first_ms=round(1000*first) if first else None, total_ms=round(1000*total))
            print(i, reply, flush=True)
            if live:
                with path.open("x", encoding="utf8") as f:
                    json.dump(row, f, ensure_ascii=False)
                if not e.calls or not e.calls[-1].get("usage"):
                    raise SystemExit("Missing final receipt")
                if any(not c.get("usage") for c in e.calls):
                    print("First stream closed before usage on rewrite", i, flush=True)
        finally:
            e.client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    os.environ.update(XIAOXING_ENABLE_MEM0="0", DEEPSEEK_BASE_URL="https://api.deepseek.com")
    if args.live:
        FOLDER.mkdir(exist_ok=True, parents=True)
    for i in range(1, 15):
        run(i, args.live)
