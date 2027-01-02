"""Offline audit of saved synthetic replies. Never regenerates or edits source receipts."""
import argparse
from collections import Counter
import json

from .p35_rollback import OUT
import recall_check
from response_policy import find_response_violations


def audit():
    for file in sorted((OUT/"memory-v2").glob("*.json")):
        row = json.loads(file.read_text(encoding="utf8"))
        if "value" not in row:
            continue
        target = row["slot"], row["value"], not row["known"]
        issue = recall_check.violation(target, row["reply"], question=row["question"])
        codes = find_response_violations(row["reply"], row["question"], only_clues=not row["known"])
        yield dict(id=row["id"], codes=codes + ([issue] if issue else []))
    for file in sorted((OUT/"extension").glob("5*.json")):
        row = json.loads(file.read_text(encoding="utf8"))
        a = file.stem.startswith("5a")
        codes = find_response_violations(row["reply"], "我回来了。" if a else "我回来啦。",
                                         mode="return", pending=("攀岩" if a else "帆船",))
        yield dict(id=file.stem, codes=codes)
    for i in (4, 8, 12):
        for arm in (["C"] if i != 8 else ["B", "C"]):
            file = OUT/"dialogues"/f"{i:02}-{arm}-4.json"
            row = json.loads(file.read_text(encoding="utf8"))
            codes = find_response_violations(row["reply"], row["message"], mode="return",
                                             pending=(("茶会", "合奏", "骑行")[i//4-1],))
            yield dict(id=file.stem, codes=codes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, choices=("before", "after", "final"))
    rows = list(audit())
    assert len(rows) == 116
    path = OUT/("offline-audit-"+parser.parse_args().tag+".json")
    with path.open("x", encoding="utf8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    print(len(rows), Counter(code for row in rows for code in row["codes"]))
    print("flagged", [row["id"] for row in rows if row["codes"]])
