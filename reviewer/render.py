"""Markdown rendering of dossiers and the collection summary."""
from __future__ import annotations


def fmt_cite(c: dict) -> str:
    parts = [c.get("paper_id", "")]
    src = c.get("source", "")
    parts.append(src)
    if c.get("page"):
        parts.append(f"p. {c['page']}")
    sec, loc_ = (c.get("section") or ""), (c.get("locator") or "")
    if (sec and len(sec) >= 4 and src.lower().endswith(".pdf") and sec != "Front matter"
            and sec.lower() not in loc_.lower()):
        parts.append(f"§ {sec}")
    if c.get("locator"):
        parts.append(c["locator"])
    loc = " · ".join(p for p in parts if p)
    q = (c.get("quote") or "").replace("\n", " ").strip()
    if len(q) > 220:
        q = q[:217] + "..."
    return f"[{loc}]" + (f" “{q}”" if q else "")


def cites(cs: list, indent: str = "  ") -> str:
    if not cs:
        return f"{indent}- _no verifiable source location_\n"
    return "".join(f"{indent}- {fmt_cite(c)}\n" for c in cs)


RUBRIC_LABEL = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"}


def rubric_label(e: dict) -> str:
    """The judging rubric's label (Verified / Contradicted / Cannot be assessed), set by
    pipeline.assign_rubric_labels; older dossiers without it fall back to the plain mapping."""
    return e.get("label") or RUBRIC_LABEL.get(e.get("verdict", ""), e.get("verdict", ""))


def verdict_label(e: dict) -> str:
    """'Contradicted (detail: Partially supported)': the rubric label first, our finer verdict when it differs."""
    lab, v = rubric_label(e), e.get("verdict", "")
    return lab if not v or RUBRIC_LABEL.get(v) == lab else f"{lab} (detail: {v})"


def render_dossier(d: dict) -> str:
    r = d.get("review", {})
    L = [f"# Review dossier — {d['paper_id']}\n"]
    if d.get("error"):
        L.append(f"> **Pipeline error:** {d['error']}. Parts of this dossier are defaults; see `error.txt`.\n")
    for w in d.get("ingest_warnings") or []:
        L.append(f"> **Warning:** {w}\n")

    L.append("## 1. Summary\n")
    L.append((d.get("summary") or "").strip() + "\n")
    st = d.get("study") or {}
    if st:
        L.append(f"*Design:* {st.get('design', '')}  \n*Sample:* {st.get('population_and_sample_size', '')}  \n"
                 f"*Data sources:* {'; '.join(st.get('data_sources', []))}\n")

    L.append("## 2. Main claims\n")
    for c in d.get("claims", []):
        L.append(f"**{c['id']}** ({c.get('importance', '')}). {c['statement']}  \n*Reported:* {c.get('reported_numbers', '')}\n")
        L.append(cites(c.get("citations", [])))
    if d.get("corrections_or_errata") and d["corrections_or_errata"].lower() not in ("none", "none supplied"):
        L.append(f"\n*Corrections/errata supplied:* {d['corrections_or_errata']}\n")

    L.append("\n## 3. Evidence check\n")
    L.append("Labels: **Verified** = the supplied materials (text, tables, data, our re-analysis) support the claim · "
             "**Contradicted** = they contradict it, or a documented problem or failed reproduction undermines it · "
             "**Cannot be assessed** = the evidence needed is not in the supplied materials. The detail in brackets is "
             "our finer four-level verdict: a *Partially supported* claim is Contradicted when the review documents "
             "something against it, otherwise Verified with the caveat stated.\n\n")
    L.append("| Claim | Label | Confidence | Basis |\n|---|---|---|---|\n")
    for e in r.get("evidence_check", []):
        L.append(f"| {e.get('claim_id', '')} | **{verdict_label(e)}** | {e.get('confidence', '')} | "
                 f"{e.get('label_basis', '')} |\n")
    for e in r.get("evidence_check", []):
        L.append(f"\n### {e.get('claim_id', '')} — {verdict_label(e)} "
                 f"({e.get('confidence', '')} confidence)\n{e.get('rationale', '')}\n")
        for x in e.get("evidence", []):
            L.append(f"- *{x.get('effect', '')}:* {x.get('finding', '')}\n")
            L.append(cites(x.get("citations", []), "    "))

    L.append("\n## 4. Data and code check\n")
    dcc = r.get("data_code_check", {})
    for key, title in (("verified", "Verified (reproduced)"), ("failed", "Failed / mismatched"), ("not_run", "Could not be run or checked")):
        items = dcc.get(key, [])
        L.append(f"\n**{title}** ({len(items)})\n\n")
        if not items:
            L.append("- none\n")
        for x in items:
            if key == "not_run":
                L.append(f"- {x['description']} — *reason:* {x.get('reason', '')}\n")
            else:
                ids = ", ".join(x.get("claim_ids", []))
                L.append(f"- {x['description']}{f' ({ids})' if ids else ''} — reported: `{x.get('reported_value', '')}`; "
                         f"reproduced: `{x.get('reproduced_value', '')}`\n")
            L.append(cites(x.get("citations", []), "    "))
    steps = d.get("reproduction_steps", [])
    if steps:
        L.append(f"\nReproduction scripts and outputs: `repro/` ({len(steps)} steps; each `step_NN.py` re-runs with "
                 f"`PAPER_DIR=<paper folder> python step_NN.py`).\n")

    L.append("\n## 5. Reporting gaps\n\n### 5a. Documented problems\n")
    probs = r.get("documented_problems", [])
    if not probs:
        L.append("- none documented\n")
    for p in sorted(probs, key=lambda p: ["critical", "major", "minor"].index(p.get("severity", "minor")) if p.get("severity") in ("critical", "major", "minor") else 3):
        ids = ", ".join(p.get("claim_ids", []))
        ver = (p.get("verification") or {}).get("verdict")
        tag = {"confirmed": " *(confirmed by an independent second check)*", "overstated": " *(severity lowered by an independent second check)*"}.get(ver, "")
        L.append(f"- **[{p.get('severity', '')}] {p.get('category', '')}** {p['problem']}{f' (affects {ids})' if ids else ''}{tag}\n")
        L.append(cites(p.get("citations", []), "    "))
    autos = d.get("automated_checks", [])
    if autos:
        L.append("\n*Automated numeric checks (deterministic recomputation from the text):*\n")
        for h in autos:
            L.append(f"- {h['check']} ({h['severity']}): {h['detail']}\n    - {fmt_cite(h['citation'])}\n")
    L.append("\n### 5b. Missing information\n")
    miss = r.get("missing_information", [])
    if not miss:
        L.append("- none noted\n")
    for m in miss:
        L.append(f"- {m['item']} — *why it matters:* {m.get('why_it_matters', '')}\n")
        if m.get("citations"):
            L.append(cites(m["citations"], "    "))

    L.append("\n## 6. Questions for the authors\n")
    for i, q in enumerate(r.get("questions_for_authors", []), start=1):
        L.append(f"{i}. {q['question']}\n")
        if q.get("citations"):
            L.append(cites(q["citations"], "    "))

    rec = r.get("recommendation", {})
    L.append(f"\n## 7. Recommendation\n\n**{rec.get('decision', '')}** — confidence: **{rec.get('confidence', '')}**\n\n{rec.get('rationale', '')}\n")

    run = d.get("run", {})
    L.append(f"\n---\n*Traceability: {run.get('citations_verified', 0)} citations verified verbatim against the source files; "
             f"{run.get('citations_rejected', 0)} rejected and removed (see `citation_audit.json`). Page numbers are PDF page "
             f"indices. Run: {run.get('seconds', '')} s, model(s) "
             f"{', '.join(f'{m} ×{n}' for m, n in (run.get('models_used') or {}).items()) or run.get('model', '')}, "
             f"est. cost ${run.get('usage', {}).get('cost_usd', 0):.3f}.*\n")
    if d.get("postprocessing_notes"):
        L.append("\n*Post-processing notes:* " + "; ".join(d["postprocessing_notes"]) + "\n")
    return "".join(L)


def render_collection(c: dict, dossiers: list, overlaps: dict, run: dict) -> str:
    L = ["# Collection summary\n\n"]
    L.append("| Paper | Recommendation | Verified | Contradicted | Cannot be assessed | Problems |\n|---|---|---|---|---|---|\n")
    for d in dossiers:
        ev = d.get("review", {}).get("evidence_check", [])
        cnt = lambda v: sum(1 for e in ev if rubric_label(e) == v)  # noqa: E731
        rec = d.get("review", {}).get("recommendation", {})
        L.append(f"| {d['paper_id']} | {rec.get('decision', '')} ({rec.get('confidence', '')}) | {cnt('Verified')} | "
                 f"{cnt('Contradicted')} | {cnt('Cannot be assessed')} | "
                 f"{len(d.get('review', {}).get('documented_problems', []))} |\n")
    L.append(f"\n## Overview\n{c.get('overview', '')}\n")
    L.append("\n## Conflicting findings across papers\n")
    for x in c.get("conflicting_findings", []) or []:
        L.append(f"- {x['description']} (papers: {', '.join(x.get('paper_ids', []))})\n{cites(x.get('citations', []), '    ')}")
    if not c.get("conflicting_findings"):
        L.append("- none identified\n")
    L.append("\n## Studies that share data or resources\n")
    for x in c.get("shared_data", []) or []:
        L.append(f"- **{x['resource']}** — {', '.join(x.get('paper_ids', []))}: {x.get('evidence', '')}\n{cites(x.get('citations', []), '    ')}")
    if not c.get("shared_data"):
        L.append("- none identified\n")
    L.append("\n*Deterministic overlap detection (identical file hashes, cohort names and accession IDs that appear in "
             "more than one paper):*\n")
    if not overlaps:
        L.append("- no data file, cohort name or accession ID appears in more than one paper\n")
    oc = c.get("overlap_citations") or {}
    for k, v in overlaps.items():
        L.append(f"- {k}: {', '.join(v)}\n{cites(oc.get(k, []), '    ')}")
    L.append("\n## Common weaknesses\n")
    for x in c.get("common_weaknesses", []) or []:
        L.append(f"- {x['issue']} ({', '.join(x.get('paper_ids', []))})\n{cites(x.get('citations', []), '    ')}")
    if not c.get("common_weaknesses"):
        L.append("- none identified\n")
    L.append("\n## Further evidence needed\n")
    for x in c.get("further_evidence_needed", []) or []:
        L.append(f"- {x['need']} ({', '.join(x.get('paper_ids', []))})\n")
        if x.get("citations"):
            L.append(cites(x["citations"], "    "))
    models = run.get("models_used") or {}
    L.append(f"\n---\n*Run: {run.get('seconds', '')} s total, est. cost ${run.get('cost_usd', 0):.3f}, "
             f"{run.get('papers', 0)} papers, model(s) "
             f"{', '.join(f'{m} ×{n}' for m, n in models.items()) or run.get('model', '')}.*\n")
    return "".join(L)
