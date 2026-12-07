"""One-screen summary of a finished run: time, cost, labels, recommendations, citations, and anything that went wrong.

    python tools/summarize_run.py outputs/<run>

Reads only the run's own files (run_report.json, */dossier.json). Exit code 1 if a paper has a pipeline error or
a fallback dossier, so that a validation script can stop on it.
"""
import json
import sys
from pathlib import Path

WARN_WORDS = ("skipped", "failed", "error", "truncated", "not accepted", "re-requested")


def main(out: Path) -> int:
    rep = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
    run = rep["run"]
    print(f"{out}: {run['papers']} papers | wall-clock {run['seconds']} s | est. ${run['cost_usd']:.3f} "
          f"(${run['cost_usd'] / max(run['papers'], 1):.3f}/paper) | {run.get('models_used')}")
    bad = 0
    for f in sorted(out.glob("*/dossier.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        r, pr = d.get("review", {}), d.get("run", {})
        labels: dict = {}
        for e in r.get("evidence_check", []):
            k = e.get("label") or e.get("verdict")
            labels[k] = labels.get(k, 0) + 1
        rec = r.get("recommendation", {})
        probs = r.get("documented_problems", [])
        sev = {s: sum(p.get("severity") == s for p in probs) for s in ("critical", "major", "minor")}
        dcc = r.get("data_code_check", {})
        print(f"\n{d['paper_id']}: {pr.get('seconds')} s, ${pr.get('usage', {}).get('cost_usd', 0):.3f} | "
              f"{rec.get('decision')} ({rec.get('confidence')}) | labels {labels} | problems {sev} | "
              f"repro verified/failed/not run {len(dcc.get('verified', []))}/{len(dcc.get('failed', []))}/"
              f"{len(dcc.get('not_run', []))} | citations kept {pr.get('citations_verified', 0)}, "
              f"rejected {pr.get('citations_rejected', 0)}")
        if d.get("error"):
            bad += 1
            print(f"   ERROR (fallback dossier): {d['error'][:200]}")
        for w in d.get("ingest_warnings") or []:
            print(f"   warning: {w[:160]}")
        for n in d.get("postprocessing_notes") or []:
            if any(w in n.lower() for w in WARN_WORDS) or n.startswith("recommendation"):
                print(f"   note: {n[:160]}")
    print(f"\n{'OK' if not bad else f'{bad} paper(s) with a pipeline error'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
