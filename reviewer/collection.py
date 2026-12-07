"""Cross-paper summary: deterministic overlap detection + one LLM synthesis call with verified citations."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from . import prompts, schemas
from .ingest import load_paper
from .locate import CitationResolver


def detect_overlaps(dossiers: list) -> dict:
    by_hash, by_cohort, by_acc = defaultdict(set), defaultdict(set), defaultdict(set)
    for d in dossiers:
        sig = d.get("shared_resource_signals") or {}
        for f in d.get("files", []):
            by_hash[f["sha256"]].add(f"{d['paper_id']}:{f['path']}")
        for c in sig.get("cohorts_or_resources", []):
            by_cohort[c].add(d["paper_id"])
        for k, vals in sig.items():
            if k in ("cohorts_or_resources", "data_file_sha256", "DOI"):
                continue
            for v in vals:
                by_acc[f"{k} {v}"].add(d["paper_id"])
    out = {}
    for h, s in by_hash.items():
        if len({x.split(':')[0] for x in s}) > 1:
            out[f"identical file (sha256 {h[:12]})"] = sorted(s)
    for k, s in list(by_cohort.items()) + list(by_acc.items()):
        if len(s) > 1:
            out[k] = sorted(s)
    return out


def _compact_dossier(d: dict) -> str:
    r = d.get("review", {})
    L = [f"### {d['paper_id']}", f"Summary: {d.get('summary', '')}"]
    st = d.get("study") or {}
    L.append(f"Design: {st.get('design', '')}; sample: {st.get('population_and_sample_size', '')}; "
             f"data sources: {'; '.join(st.get('data_sources', []))}")
    ev = {e["claim_id"]: e for e in r.get("evidence_check", [])}
    for c in d.get("claims", []):
        e = ev.get(c["id"], {})
        q = c.get("citations", [{}])[0] if c.get("citations") else {}
        L.append(f"- {c['id']}: {c['statement']} -> {e.get('verdict', '?')} | cite: source={q.get('source', '')} "
                 f"page={q.get('page', 0)} quote=\"{q.get('quote', '')}\"")
    for p in r.get("documented_problems", [])[:8]:
        q = p["citations"][0] if p.get("citations") else {}
        L.append(f"- PROBLEM [{p.get('severity')}]: {p['problem']} | cite: source={q.get('source', '')} page={q.get('page', 0)} "
                 f"quote=\"{q.get('quote', '')}\"")
    rec = r.get("recommendation", {})
    L.append(f"Recommendation: {rec.get('decision', '')} ({rec.get('confidence', '')})")
    return "\n".join(L)


def summarise_collection(dossiers: list, collection_dir: Path, llm, log=print) -> tuple[dict, dict, list]:
    overlaps = detect_overlaps(dossiers)
    signals_txt = json.dumps({"overlaps_between_papers": overlaps,
                              "per_paper": {d["paper_id"]: {k: v for k, v in (d.get("shared_resource_signals") or {}).items()
                                                            if k != "data_file_sha256"} for d in dossiers}}, indent=1)
    task = prompts.COLLECTION_TASK.format(signals=signals_txt, dossiers="\n\n".join(_compact_dossier(d) for d in dossiers))
    audit: list = []
    try:
        summary, _ = llm.structured(prompts.COLLECTION_SYSTEM, [{"type": "text", "text": task}], schemas.COLLECTION, "collection")
    except Exception as e:
        log(f"[collection] LLM summary failed: {e}")
        summary = {"overview": f"Automatic synthesis failed ({e}); see the deterministic overlap table and per-paper dossiers.",
                   "conflicting_findings": [], "shared_data": [], "common_weaknesses": [], "further_evidence_needed": []}
    # verify citations against each paper's own files
    resolvers = {}
    for section in ("conflicting_findings", "shared_data"):
        for item in summary.get(section, []) or []:
            good = []
            for c in item.get("citations", []):
                pid = c.get("paper_id", "")
                folder = collection_dir / pid
                if not folder.is_dir():
                    audit.append({"where": section, "claimed": c, "ok": False, "status": "unknown paper_id"})
                    continue
                if pid not in resolvers:
                    resolvers[pid] = CitationResolver(load_paper(folder))
                r = resolvers[pid].resolve(c)
                audit.append({"where": section, "claimed": c, "ok": r.ok, "status": r.status})
                if r.ok:
                    good.append({"paper_id": pid, "source": r.source, "page": r.page, "section": r.section,
                                 "locator": r.locator or c.get("locator", ""), "quote": c.get("quote", "")})
            item["citations"] = good
    return summary, overlaps, audit
