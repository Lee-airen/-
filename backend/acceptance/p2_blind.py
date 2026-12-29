"""Prepare an anonymized local comparison and a separate, private answer key."""
import argparse
import json
import random

from .p2_eval import ROOT, digest, summarize
from .p2_report import read


def inputs(row):
    return [(t["at"], t["message"], t["stream"]) for t in row["turns"]]


def prepare(tag):
    if not tag.replace("_","").replace("-","").isalnum() or tag == "old":
        raise ValueError("Invalid tag")
    for name in ("old",tag):
        manifest = json.loads((ROOT/name/"story"/"manifest.json").read_text())
        if not manifest["live"]:
            raise ValueError("Only live comparisons are valid")
    old, new = [read(name,"story") for name in ("old",tag)]
    if len(old)!=len(new) or len(new)!=12 or summarize("story",old+new)["errors"]:
        raise ValueError("Missing stories")
    deck, key = [], []
    rng = random.SystemRandom()
    sides = [True,False]*6
    rng.shuffle(sides)
    for i,(a,b) in enumerate(zip(old,new)):
        if a["state"]!=b["state"] or inputs(a)!=inputs(b):
            raise ValueError("Unequal conditions")
        left,right = (a,b) if sides[i] else (b,a)
        if any(not t["reply"].strip() for t in a["turns"]+b["turns"]):
            raise ValueError("Empty reply")
        deck.append(dict(state=a["state"],turns=[
            dict(at=l["at"],message=l["message"],A=l["reply"],B=r["reply"])
            for l,r in zip(left["turns"],right["turns"])]))
        key.append("B" if sides[i] else "A")
    dest = ROOT/tag/"review"
    dest.mkdir()
    for name,items in (("pairs",deck),("key",key)):
        (dest/f"{name}.json").write_text(json.dumps(items,indent=2,ensure_ascii=False),encoding="utf8")
    print("Comparison",digest(deck))


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("tag")
    prepare(parser.parse_args().tag)
