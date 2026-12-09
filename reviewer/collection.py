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
            if f.get("bytes", 1):  # empty files (an empty __init__.py) are identical everywhere and mean nothing
                by_hash[f["sha256"]].add(f"{d['paper_id']}:{f['path']}")
        for c in sig.get("cohorts_or_resources", []):
            by_cohort[c].add(d["paper_id"])
        for k, vals in sig.items():
            if k in ("cohorts_or_resources", "data_file_sha256", "DOI", "locations") or not isinstance(vals, list):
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
        L.append(f"- {c['id']}: {c['statement']} -> {e.get('label') or e.get('verdict', '?')} | cite: source={q.get('source', '')} "
                 f"page={q.get('page', 0)} quote=\"{q.get('quote', '')}\"")
    for p in r.get("documented_problems", [])[:8]:
        q = p["citations"][0] if p.get("citations") else {}
        L.append(f"- PROBLEM [{p.get('severity')}]: {p['problem']} | cite: source={q.get('source', '')} page={q.get('page', 0)} "
                 f"quote=\"{q.get('quote', '')}\"")
    rec = r.get("recommendation", {})
    L.append(f"Recommendation: {rec.get('decision', '')} ({rec.get('confidence', '')})")
    return "\n".join(L)


def overlap_citations(dossiers: list, overlaps: dict) -> dict:
    """Deterministic citations for each detected overlap: where each paper mentions the shared resource."""
    out = {}
    for name, members in overlaps.items():
        cs = []
        for d in dossiers:
            if d["paper_id"] not in {m.split(":")[0] for m in members}:
                continue
            loc = ((d.get("shared_resource_signals") or {}).get("locations") or {}).get(name)
            if loc:
                cs.append({"paper_id": d["paper_id"], **loc})
            elif name.startswith("identical file"):
                for m in members:
                    pid, _, path = m.partition(":")
                    if pid == d["paper_id"]:
                        cs.append({"paper_id": pid, "source": path, "page": 0, "locator": "whole file (SHA-256 match)",
                                   "quote": ""})
        out[name] = cs
    return out


def summarise_collection(dossiers: list, collection_dir: Path, llm, log=print, effort=None) -> tuple[dict, dict, list]:
    overlaps = detect_overlaps(dossiers)
    sig_locs = {d["paper_id"]: ((d.get("shared_resource_signals") or {}).get("locations") or {}) for d in dossiers}
    signals_txt = json.dumps({"overlaps_between_papers": overlaps,
                              "per_paper_signals_with_locations": sig_locs}, indent=1, ensure_ascii=False)
    task = prompts.COLLECTION_TASK.format(signals=signals_txt, dossiers="\n\n".join(_compact_dossier(d) for d in dossiers))
    audit: list = []
    try:
        summary, _ = llm.structured(prompts.COLLECTION_SYSTEM, [{"type": "text", "text": task}], schemas.COLLECTION, "collection", effort=effort)
    except Exception as e:
        log(f"[collection] LLM summary failed: {e}")
        summary = {"overview": f"Automatic synthesis failed ({e}); see the deterministic overlap table and per-paper dossiers.",
                   "conflicting_findings": [], "shared_data": [], "common_weaknesses": [], "further_evidence_needed": []}
    resolvers = {}

    def verify(c, where):
        pid = c.get("paper_id", "")
        folder = collection_dir / pid
        if pid and not folder.is_dir() and collection_dir.name == pid:
            folder = collection_dir  # --collection pointed at one paper folder
        if not pid or not folder.is_dir():
            audit.append({"where": where, "claimed": c, "ok": False, "status": "unknown paper_id"})
            return None
        if pid not in resolvers:
            resolvers[pid] = CitationResolver(load_paper(folder))
        if c.get("page") == 0 and c.get("locator", "").startswith("whole file"):
            ok = (folder / c.get("source", "")).is_file()
            audit.append({"where": where, "claimed": c, "ok": ok, "status": "file hash" if ok else "missing file"})
            return dict(c, section="") if ok else None
        r = resolvers[pid].resolve(c)
        audit.append({"where": where, "claimed": c, "ok": r.ok, "status": r.status})
        if not r.ok:
            return None
        return {"paper_id": pid, "source": r.source, "page": r.page, "section": r.section,
                "locator": r.locator or c.get("locator", ""), "quote": c.get("quote", "")}

    dropped = []
    for section in ("conflicting_findings", "shared_data", "common_weaknesses", "further_evidence_needed"):
        kept = []
        for item in summary.get(section, []) or []:
            good = [g for g in (verify(c, section) for c in item.get("citations", [])) if g]
            if section == "shared_data":  # add the deterministic locations of the resource in each paper
                name = (item.get("resource") or "").lower()
                for pid in item.get("paper_ids", []):
                    for k, loc in sig_locs.get(pid, {}).items():
                        if k.lower() in name or name in k.lower():
                            g = verify({"paper_id": pid, **loc}, section + " (signal)")
                            if g and all((g["paper_id"], g["page"], g["quote"]) != (x["paper_id"], x["page"], x["quote"]) for x in good):
                                good.append(g)
            item["citations"] = good
            if good or section == "further_evidence_needed":
                kept.append(item)
            else:
                dropped.append({"section": section, "item": item})
        summary[section] = kept
    if dropped:
        summary["dropped_uncited"] = dropped
        log(f"[collection] dropped {len(dropped)} uncited item(s)")
    oc = overlap_citations(dossiers, overlaps)
    summary["overlap_citations"] = {k: [g for g in (verify(c, "overlap") for c in cs) if g] for k, cs in oc.items()}
    return summary, overlaps, audit
