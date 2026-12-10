"""Score a run on a planted-error collection: was each planted error reported as a problem?

    python evaluation/score_planted.py --out outputs/planted1 --key ../planted_test/planted_answer_key.json [--json]

An error counts as detected when a documented problem, a failed data/code check, a 'contradicts'/'limits'
evidence item or an automated check mentions the planted value (the number that is in "replace" but not in
"find") - a strict, transparent heuristic. Only papers that have a dossier in --out are scored.

Also reported: whether the claim the review ties to each planted error is labelled Contradicted (the judging
rubric's label). To compare models/settings: severity given to each detected error, how many major/critical
problems do not match any planted error (candidates for false alarms - some are real problems of the original
paper), citations kept/rejected, time, calls and tokens.
"""
import argparse
import copy
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def problem_items(d: dict) -> list[tuple[str, str]]:
    """(text, severity) of everything that reports a problem."""
    r = d.get("review", {})
    out = [(p["problem"] + " " + " ".join(c.get("quote", "") for c in p.get("citations", [])), p.get("severity", ""))
           for p in r.get("documented_problems", [])]
    out += [(f"{x['description']} {x.get('reported_value', '')} {x.get('reproduced_value', '')}", "failed-check")
            for x in r.get("data_code_check", {}).get("failed", [])]
    for e in r.get("evidence_check", []):
        for x in e.get("evidence", []):
            if x.get("effect") in ("contradicts", "limits"):
                out.append((x["finding"], f"evidence:{e.get('verdict', '')}"))
    out += [(h["detail"] + " " + h["citation"]["quote"], "auto-check") for h in d.get("automated_checks", [])]
    return out


def planted_numbers(e: dict) -> list[str]:
    """Patterns that identify the planted error: the spec's "match" regexes (for wording errors), else the numbers
    that are in "replace" but not in "find"."""
    if e.get("match"):
        return ["re:" + m for m in e["match"]]
    return [n for n in re.findall(r"\d+(?:\.\d+)?", e["replace"]) if n not in re.findall(r"\d+(?:\.\d+)?", e["find"])]


def mentions(text: str, nums: list[str]) -> bool:
    return any(re.search(n[3:], text, re.I) if n.startswith("re:") else
               re.search(rf"(?<![\d.]){re.escape(n)}(?![\d])", text) for n in nums)


def claims_hit(d: dict, nums: list[str]) -> tuple[list, list]:
    """Claims that the review ties to the planted error (through a problem, a failed check or an evidence item that
    mentions it), and those of them labelled Contradicted - the rubric's measure."""
    r = d.get("review", {})
    if any("label" not in e for e in r.get("evidence_check", [])):  # dossier from before the rubric labels
        from reviewer.pipeline import assign_rubric_labels
        r = copy.deepcopy(r)
        assign_rubric_labels(r)
    ids: set = set()
    for p in r.get("documented_problems", []):
        if mentions(p["problem"] + " " + " ".join(c.get("quote", "") for c in p.get("citations", [])), nums):
            ids |= set(p.get("claim_ids", [])) | set(p.get("contradicts_claims", []))
    for x in r.get("data_code_check", {}).get("failed", []):
        if mentions(f"{x['description']} {x.get('reported_value', '')} {x.get('reproduced_value', '')}", nums):
            ids |= set(x.get("claim_ids", []))
    labels = {}
    for e in r.get("evidence_check", []):
        labels[e.get("claim_id")] = e.get("label")
        for x in e.get("evidence", []):
            if x.get("effect") in ("contradicts", "limits") and mentions(
                    x.get("finding", "") + " " + " ".join(c.get("quote", "") for c in x.get("citations", [])), nums):
                ids.add(e.get("claim_id"))
    ids &= set(labels)
    return sorted(ids), sorted(i for i in ids if labels[i] == "Contradicted")


def score(out: Path, key: list) -> dict:
    res = {"errors": [], "papers": {}}
    papers = sorted({e["paper"] for e in key if (out / e["paper"] / "dossier.json").exists()})
    dossiers = {p: json.loads((out / p / "dossier.json").read_text(encoding="utf-8")) for p in papers}
    for e in key:
        if e["paper"] not in dossiers:
            continue
        nums = planted_numbers(e)
        items = problem_items(dossiers[e["paper"]])
        found = [(t, s) for t, s in items if mentions(t, nums)]
        sevs = sorted({s for _, s in found})
        tied, contra = claims_hit(dossiers[e["paper"]], nums)
        res["errors"].append({"id": e["id"], "paper": e["paper"], "detected": bool(found), "how": sevs,
                              "claims": tied, "contradicted": contra,
                              "expected": e["expected"], "evidence": [t[:160] for t, _ in found[:2]]})
    for p, d in dossiers.items():
        nums = [n for e in key if e["paper"] == p for n in planted_numbers(e)]
        probs = d.get("review", {}).get("documented_problems", [])
        serious = [x for x in probs if x.get("severity") in ("major", "critical")]
        unmatched = [x["problem"][:140] for x in serious
                     if not mentions(x["problem"] + " " + " ".join(c.get("quote", "") for c in x.get("citations", [])), nums)]
        run = d.get("run", {})
        u = run.get("usage", {})
        verdicts = {}  # rubric label (finer verdict)
        for ev in d.get("review", {}).get("evidence_check", []):
            k = f"{ev.get('label', '?')} ({ev.get('verdict')})"
            verdicts[k] = verdicts.get(k, 0) + 1
        res["papers"][p] = {"problems": len(probs), "major_or_critical": len(serious), "unmatched_major": unmatched,
                            "citations_kept": run.get("citations_verified", 0), "citations_rejected": run.get("citations_rejected", 0),
                            "seconds": run.get("seconds"), "calls": u.get("calls"), "input_tokens": u.get("input_tokens"),
                            "output_tokens": u.get("output_tokens"), "cache_read": u.get("cache_read_tokens"),
                            "models_used": run.get("models_used"), "verdicts": verdicts,
                            "recommendation": d.get("review", {}).get("recommendation", {}).get("decision"),
                            "error": d.get("error")}
    n = len(res["errors"])
    res["recall"] = f"{sum(e['detected'] for e in res['errors'])}/{n}"
    res["labelled_contradicted"] = f"{sum(bool(e['contradicted']) for e in res['errors'])}/{n}"
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = score(Path(a.out), json.loads(Path(a.key).read_text(encoding="utf-8")))
    if a.json:
        print(json.dumps(res, indent=1, ensure_ascii=False))
        return
    for e in res["errors"]:
        lab = f"Contradicted {','.join(e['contradicted'])}" if e["contradicted"] else (
            f"tied to {','.join(e['claims'])}, not Contradicted" if e["claims"] else "not tied to a claim")
        print(f"{e['id']} {'DETECTED' if e['detected'] else 'missed  '} {','.join(e['how']):28s} | {lab:32s} | {e['expected'][:60]}")
        for t in e["evidence"]:
            print("      ->", t.replace("\n", " "))
    for p, s in res["papers"].items():
        print(f"\n{p}: {s['recommendation']} | verdicts {s['verdicts']} | problems {s['problems']} (major+ {s['major_or_critical']}) "
              f"| citations {s['citations_kept']}/{s['citations_rejected']} | {s['seconds']} s, {s['calls']} calls, "
              f"in {s['input_tokens']} (+{s['cache_read']} cached), out {s['output_tokens']} | {s['models_used']}"
              + (f" | ERROR {s['error']}" if s["error"] else ""))
        for u in s["unmatched_major"]:
            print("    other major+:", u)
    print(f"\nRecall: {res['recall']} | claim labelled Contradicted: {res['labelled_contradicted']}")


if __name__ == "__main__":
    main()
