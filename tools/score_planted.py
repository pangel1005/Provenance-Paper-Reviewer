"""Score a run on a planted-error collection: was each planted error reported as a problem?

    python tools/score_planted.py --out outputs/planted1 --key ../planted_test/planted_answer_key.json

An error counts as detected when a documented problem, a failed data/code check, or a 'contradicts'/'limits'
evidence item mentions the planted value (spec field "replace"'s number) - a strict, transparent heuristic.
"""
import argparse
import json
import re
from pathlib import Path


def problem_texts(d: dict) -> list[str]:
    r = d.get("review", {})
    out = [p["problem"] + " " + " ".join(c.get("quote", "") for c in p.get("citations", [])) for p in r.get("documented_problems", [])]
    out += [f"{x['description']} {x.get('reported_value', '')} {x.get('reproduced_value', '')}" for x in r.get("data_code_check", {}).get("failed", [])]
    for e in r.get("evidence_check", []):
        for x in e.get("evidence", []):
            if x.get("effect") in ("contradicts", "limits"):
                out.append(x["finding"])
    out += [h["detail"] + " " + h["citation"]["quote"] for h in d.get("automated_checks", [])]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--key", required=True)
    a = ap.parse_args()
    key = json.loads(Path(a.key).read_text(encoding="utf-8"))
    hits = 0
    for e in key:
        dj = Path(a.out) / e["paper"] / "dossier.json"
        if not dj.exists():
            print(f"{e['id']}: NO DOSSIER")
            continue
        texts = problem_texts(json.loads(dj.read_text(encoding="utf-8")))
        planted_nums = [n for n in re.findall(r"\d+(?:\.\d+)?", e["replace"]) if n not in re.findall(r"\d+(?:\.\d+)?", e["find"])]
        found = [t for t in texts if any(re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", t) for n in planted_nums)]
        hits += bool(found)
        print(f"{e['id']} {'DETECTED' if found else 'missed  '} | {e['expected'][:80]}")
        for t in found[:2]:
            print("      ->", t[:160].replace("\n", " "))
    print(f"\nRecall: {hits}/{len(key)}")


if __name__ == "__main__":
    main()
