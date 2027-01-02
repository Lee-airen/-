"""Read-only receipt audit for P3-5. Never infer charges from missing usage."""
import json
import math
from statistics import median

from .p35_rollback import OUT


def summarize(folder):
    paths = sorted(p for p in folder.glob("*.json") if p.name != "manifest.json")
    rows, broken = [], []
    for path in paths:
        try:
            rows.append(json.loads(path.read_text(encoding="utf8")))
        except (ValueError, OSError):
            broken.append(path.name)
    calls = [c for row in rows for c in row.get("calls", [row])]
    locks = list(folder.glob("call-*.lock"))
    reservations = len(locks) if locks else len(paths)
    receipts = [c["usage"] for c in calls if c.get("usage")]
    stats = dict(cases=len(rows), requests=reservations, receipts=len(receipts), missing=reservations-len(receipts),
                 errors=[c.get("error") or c.get("failure") for c in calls if c.get("failure") or c.get("error")],
                 incomplete=broken, rewrites=sum(bool(r.get("diag",{}).get("retried")) for r in rows),
                 fallback=sum(bool(r.get("diag",{}).get("fallback")) for r in rows))
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        stats[key] = sum(c.get(key) or 0 for c in receipts)
    for key in ("first_ms", "total_ms"):
        values = sorted(r[key] for r in rows if r.get(key) is not None)
        if values:
            stats[key] = [median(values), values[math.ceil(.95*len(values))-1]]
    return stats


def main():
    ledger = {name:summarize(OUT/name) for name in ("pairs", "retest", "memory", "spot",
              "memory-v2", "dialogues", "holdout", "extension") if (OUT/name).exists()}
    fields = ("requests", "receipts", "missing", "rewrites", "fallback",
              "prompt_tokens", "completion_tokens", "total_tokens")
    totals = {field:sum(row[field] for row in ledger.values()) for field in fields}
    (OUT/"ledger.json").write_text(json.dumps(dict(ledger=ledger,totals=totals),indent=2),encoding="utf8")
    print(totals)
    for name, data in ledger.items():
        print(name, data["requests"], data["missing"], data["errors"], data["incomplete"])


if __name__ == "__main__":
    main()
