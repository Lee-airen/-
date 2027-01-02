"""Post-panel checks, shared 90-call ledger. Never include these in the ballot."""
import os
from .config import load_api_key
from .p35_dialogues import trajectory
from .p35_rollback import OUT
from .p35_story import STATES


def check(i):
    if i == 10:
        return "friends", 0, "", ("管理员昨天帮我找到了丢的钥匙。", "想谢谢他，帮我写一句吧。", "再随意一点，只说感谢。")
    # Respect the scope of a note, preserve uncertainty, reopen with a personal thought.
    scripts = (
        ("门卫帮我收了一束花，我还没拆包装。", "想谢谢他帮忙代收，帮我拟一句吧。",
         "再简单一点，只谢他代收。", "我已经发了，先不聊这个了。"),
        ("桥边的路灯闪了三下。", "我估计是线路受潮。", "我还看见有工人在旁边。",
         "昨天哪一件是我猜的？"),
        ("我打算参加配音比赛。", "先别提配音比赛了。", "朋友的配音比赛拿了奖。",
         "继续聊我的配音比赛吧。"),
    )
    return STATES[i-7], 3 if i == 9 else 0, "", scripts[i-7]


if __name__ == "__main__":
    folder = OUT/"round02"/"dialogues"
    import sys
    final = sys.argv[1:] == ["--thanks"]
    if len(list(folder.glob("call-*.lock"))) != (84 if final else 72):
        raise SystemExit("Unexpected request count")
    key = load_api_key()
    if not key:
        raise SystemExit("Missing key")
    os.environ.update(DEEPSEEK_API_KEY=key, DEEPSEEK_BASE_URL="https://api.deepseek.com",
                      XIAOXING_ENABLE_MEM0="0")
    (folder/("thanks.start" if final else "checks.start")).touch(exist_ok=False)
    for n in ([10] if final else range(7, 10)):
        trajectory(n, "C", folder, True, check, cap=90)
