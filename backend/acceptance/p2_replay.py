"""Check the current pipeline against a local synthetic trace without calling a model."""
import argparse
from types import SimpleNamespace
from unittest.mock import patch

from . import p2_eval
from .p2_report import read


def outcome(suite, row):
    if suite == "write":
        return (row["blocked"], row["gate"], [(m["slot"], m["value"]) for m in row["facts"]])
    return [(t["reply"], t["selected"], t["after"]["memories"], t["after"]["relationship"])
            for t in row.get("turns", [row])]


def replay_one(suite, item, row):
    calls = [c for t in row.get("turns", [row]) for c in t["calls"]]
    pending = iter(calls)
    errors = set()
    factory = p2_eval.make_engine

    def build(folder, live):
        if live:
            raise ValueError("Offline replay only")
        engine = factory(folder, False)

        def replay(**kwargs):
            call = next(pending, None)
            if not call or "raw" not in call:
                errors.add("missing recording")
                raise ValueError("No matching response")
            if kwargs["messages"] != call["messages"]:
                errors.add("prompt")
            if bool(kwargs.get("stream")) != call["stream"]:
                errors.add("stream")
            engine.calls.append(dict(extraction=call["extraction"], stream=call["stream"]))
            part = SimpleNamespace(content=call["raw"])
            response = SimpleNamespace(choices=[SimpleNamespace(message=part, delta=part)])
            return iter([response]) if call["stream"] else response

        engine.client.chat.completions.create = replay
        return engine

    with patch.object(p2_eval, "make_engine", side_effect=build):
        current = p2_eval.worker((suite, row["index"], item, False))
    if next(pending, None) is not None:
        errors.add("unused recording")
    if outcome(suite, row) != outcome(suite, current):
        errors.add("outcome")
    return len(calls), sorted(errors)


def verify(tag, suite):
    rows = read(tag, suite)
    items = p2_eval.fixtures(suite)
    changes = {}
    calls = 0
    for item, row in zip(items, rows, strict=True):
        count, errors = replay_one(suite, item, row)
        calls += count
        if errors:
            changes[row["index"]] = errors
    print(tag, suite, "samples", len(rows), "calls", calls, "differences", changes, flush=True)
    return not changes


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", nargs="+", help="tag/suite")
    args = parser.parse_args()
    results = [verify(*batch.split("/")) for batch in args.batches]
    raise SystemExit(0 if all(results) else 1)
