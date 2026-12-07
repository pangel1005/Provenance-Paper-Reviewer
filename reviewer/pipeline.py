"""Per-paper review pipeline: ingest -> automated checks -> claim extraction -> reproduction agent ->
citation verification (+1 repair round) -> calibrated post-processing -> dossier files."""
from __future__ import annotations

import copy
import json
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import prompts, schemas
from .checks import number_audit, quantifier_leads, run_text_checks, shared_resource_signals
from .ingest import bundle_for_prompt, load_paper
from .locate import CitationResolver, verify_citations
from .render import render_dossier
from .sandbox import Sandbox


def _count_cites(obj) -> int:
    if isinstance(obj, dict):
        return sum(len(v) if k == "citations" and isinstance(v, list) else _count_cites(v) for k, v in obj.items())
    if isinstance(obj, list):
        return sum(_count_cites(v) for v in obj)
    return 0


def _uncited(data: dict) -> list:
    """Paths of findings that must carry evidence but came back with no citation at all (a cheaper model writing
    JSON from a prompt-specified schema sometimes leaves the arrays empty)."""
    out = []
    for i, e in enumerate(data.get("evidence_check", []) or []):
        for j, x in enumerate(e.get("evidence", []) or []):
            if not x.get("citations"):
                out.append(f"evidence_check[{i}].evidence[{j}] ({str(x.get('finding', ''))[:70]!r})")
    for i, p in enumerate(data.get("documented_problems", []) or []):
        if not p.get("citations"):
            out.append(f"documented_problems[{i}] ({str(p.get('problem', ''))[:70]!r})")
    for k in ("verified", "failed"):
        for i, x in enumerate((data.get("data_code_check") or {}).get(k, []) or []):
            if not x.get("citations"):
                out.append(f"data_code_check.{k}[{i}] ({str(x.get('description', ''))[:70]!r})")
    return out


def _verify_with_repair(llm, data, convo, resolver, schema, stage, system, audit, tools=False, effort="low"):
    """Verify citations; if some fail or findings have none, ask the model once to fix them; keep the better version."""
    first = copy.deepcopy(data)
    a1: list = []
    kept1 = verify_citations(first, resolver, a1)
    failures = [a for a in a1 if not a["ok"]]
    missing = _uncited(data)
    if not failures and not missing:
        audit.extend(a1)
        return first, convo
    lines = "\n".join(f"- at {f['where']}: source={f['claimed'].get('source')!r} page={f['claimed'].get('page')} "
                      f"quote={f['claimed'].get('quote', '')[:160]!r} -> {f['status']}" for f in failures[:60])
    if missing:
        lines += ("\n" if lines else "") + "\n".join(f"- at {m}: NO citation given -> add verbatim citation(s)"
                                                     for m in missing[:40])
    try:
        fixed, convo2 = llm.continue_structured(system, convo, prompts.REPAIR_TASK.format(failures=lines), schema,
                                                stage + "_repair", tools=[1] if tools else None, effort=effort)
    except Exception as e:  # repair is best-effort
        audit.extend(a1)
        audit.append({"where": stage, "repair_error": str(e)[:300]})
        return first, convo
    a2: list = []
    kept2 = verify_citations(fixed, resolver, a2)
    if kept2 >= kept1:
        audit.extend(a2)
        audit.append({"where": stage, "repair": f"used repaired answer ({kept1} -> {kept2} verified citations)"})
        return fixed, convo2
    audit.extend(a1)
    audit.append({"where": stage, "repair": f"kept original answer ({kept1} >= {kept2})"})
    return first, convo


def _postprocess(claims: list, review: dict, log_notes: list) -> dict:
    ids = [c["id"] for c in claims]
    ev = {e.get("claim_id"): e for e in review.get("evidence_check", [])}
    out_ev = []
    for cid in ids:
        e = ev.get(cid)
        if e is None:
            e = {"claim_id": cid, "verdict": "Cannot be assessed", "confidence": "Low",
                 "rationale": "The review produced no evaluation for this claim.", "evidence": []}
            log_notes.append(f"{cid}: no evaluation returned; set to Cannot be assessed")
        e["evidence"] = [x for x in e.get("evidence", []) if x.get("citations")]
        if not e["evidence"] and e.get("verdict") != "Cannot be assessed":
            log_notes.append(f"{cid}: verdict '{e.get('verdict')}' had no verifiable evidence; downgraded")
            e["rationale"] = ("[Automatically downgraded: none of the cited evidence could be located verbatim in the "
                              "supplied materials.] " + e.get("rationale", ""))
            e["verdict"], e["confidence"] = "Cannot be assessed", "Low"
        out_ev.append(e)
    review["evidence_check"] = out_ev
    dcc = review.setdefault("data_code_check", {"verified": [], "failed": [], "not_run": []})
    for k in ("verified", "failed"):
        before = len(dcc.get(k, []))
        dcc[k] = [x for x in dcc.get(k, []) if x.get("citations")]
        if len(dcc[k]) < before:
            log_notes.append(f"data_code_check.{k}: {before - len(dcc[k])} item(s) dropped (no verifiable citation)")
    before = len(review.get("documented_problems", []))
    review["documented_problems"] = [x for x in review.get("documented_problems", []) if x.get("citations")]
    if len(review["documented_problems"]) < before:
        log_notes.append(f"documented_problems: {before - len(review['documented_problems'])} dropped (no verifiable citation)")
    return review


DECISION_ORDER = ["Accept", "Minor revision", "Major revision", "Reject"]


def verify_problems(llm, paper_id: str, review: dict, log_notes: list, log=print) -> dict:
    """Independent second referee: sees each documented problem with only its (already verified) quotes and
    confirms it, lowers its severity, or rejects it. One small call; cuts false alarms and fixes severities."""
    probs = review.get("documented_problems", [])
    if not probs:
        return review
    lines = []
    for i, p in enumerate(probs):
        q = "\n".join(f"    [{c.get('source', '')} p.{c.get('page', 0)} {c.get('locator', '')}] \"{c.get('quote', '')}\""
                      for c in p.get("citations", []))
        lines.append(f"#{i} ({p.get('severity', '')}, {p.get('category', '')}) {p.get('problem', '')}\n{q}")
    try:
        out, _ = llm.structured(prompts.VERIFY_SYSTEM, [{"type": "text", "text": prompts.VERIFY_TASK.format(
            paper_id=paper_id, items="\n\n".join(lines))}], schemas.VERIFY, "verify", effort="medium")
    except Exception as e:  # the review stands as it is
        log_notes.append(f"problem verification skipped ({type(e).__name__})")
        return review
    by_idx = {x.get("index"): x for x in out.get("items", []) if isinstance(x.get("index"), int)}
    kept = []
    for i, p in enumerate(probs):
        v = by_idx.get(i)
        if not v:
            kept.append(p)
            continue
        if v.get("verdict") in ("not_shown", "duplicate"):
            log_notes.append(f"problem dropped by verifier ({v.get('verdict')}): {p.get('problem', '')[:90]} "
                             f"({v.get('reason', '')[:120]})")
            continue
        new = v.get("severity")
        if new in ("critical", "major", "minor") and new != p.get("severity"):
            log_notes.append(f"problem severity {p.get('severity')} -> {new} by verifier: {p.get('problem', '')[:80]}")
            p["severity"] = new
        p["verification"] = {"verdict": v.get("verdict"), "reason": v.get("reason", "")}
        kept.append(p)
    review["documented_problems"] = kept
    log(f"[{paper_id}] verifier: {len(kept)}/{len(probs)} problems kept")
    return review


def calibrate_recommendation(claims: list, review: dict, log_notes: list) -> dict:
    """Deterministic floor on the recommendation so it cannot contradict the review's own findings.

    critical problem, or a primary claim Not supported  -> at least Major revision
    major problem, any claim Not supported, or a failed reproduction -> at least Minor revision
    >= 1/3 of claims Cannot be assessed -> confidence at most Medium
    """
    rec = review.setdefault("recommendation", {})
    probs = review.get("documented_problems", [])
    ev = review.get("evidence_check", [])
    primary = {c["id"] for c in claims if c.get("importance") == "primary"}
    # claim level: a claim cannot stay "Supported" when the review itself documents a major/critical problem with it
    # or a failed reproduction of it (the prompt's own rule, enforced)
    flagged: dict = {}
    for p in probs:
        if p.get("severity") in ("major", "critical"):
            for cid in p.get("claim_ids", []) or []:
                flagged.setdefault(cid, f"a {p['severity']} documented problem")
    for x in review.get("data_code_check", {}).get("failed", []) or []:
        for cid in x.get("claim_ids", []) or []:
            flagged.setdefault(cid, "a failed reproduction")
    for e in ev:
        if e.get("verdict") == "Supported" and e.get("claim_id") in flagged:
            reason = flagged[e["claim_id"]]
            e["verdict"] = "Partially supported"
            e["rationale"] = (f"[Calibrated from 'Supported': the review documents {reason} affecting this claim.] "
                              + e.get("rationale", ""))
            log_notes.append(f"{e['claim_id']}: Supported -> Partially supported ({reason})")
    floor, why = 0, []
    if any(p.get("severity") == "critical" for p in probs):
        floor, why = max(floor, 2), why + ["a critical documented problem"]
    if any(e.get("verdict") == "Not supported" and e.get("claim_id") in primary for e in ev):
        floor, why = max(floor, 2), why + ["a primary claim is not supported"]
    if any(p.get("severity") == "major" for p in probs):
        floor, why = max(floor, 1), why + ["a major documented problem"]
    if any(e.get("verdict") == "Not supported" for e in ev):
        floor, why = max(floor, 1), why + ["a claim is not supported"]
    if review.get("data_code_check", {}).get("failed"):
        floor, why = max(floor, 1), why + ["a reproduction check failed"]
    cur = rec.get("decision", "Major revision")
    cur_i = DECISION_ORDER.index(cur) if cur in DECISION_ORDER else 2
    if cur_i < floor:
        rec["decision"] = DECISION_ORDER[floor]
        rec["rationale"] = (f"[Calibrated from '{cur}' to '{rec['decision']}' because the review documents "
                            f"{', '.join(why)}.] " + rec.get("rationale", ""))
        log_notes.append(f"recommendation raised from {cur} to {rec['decision']} ({'; '.join(why)})")
    n_ca = sum(1 for e in ev if e.get("verdict") == "Cannot be assessed")
    if ev and n_ca / len(ev) >= 1 / 3 and rec.get("confidence") == "High":
        rec["confidence"] = "Medium"
        log_notes.append(f"recommendation confidence capped at Medium ({n_ca}/{len(ev)} claims cannot be assessed)")
    return review


def _limit_words(text: str, n: int = 150) -> str:
    """The dossier summary must be <=150 words: cut at the last full sentence that fits."""
    words = text.split()
    if len(words) <= n:
        return text
    cut = " ".join(words[:n])
    end = max(cut.rfind(". "), cut.rfind(".\n"))
    return cut[: end + 1] if end > len(cut) // 2 else cut + " …"


def _fallback_dossier(paper_id, extract, error):
    claims = (extract or {}).get("claims", [])
    return {
        "paper_id": paper_id,
        "summary": (extract or {}).get("summary", "The automated review could not be completed for this paper."),
        "study": (extract or {}).get("study", {}),
        "claims": claims,
        "review": {
            "evidence_check": [{"claim_id": c["id"], "verdict": "Cannot be assessed", "confidence": "Low",
                                "rationale": "The automated evidence check failed for this paper; no verdict is given.",
                                "evidence": []} for c in claims],
            "data_code_check": {"verified": [], "failed": [], "not_run": [
                {"description": "All data and code checks", "reason": f"pipeline error: {error[:300]}", "citations": []}]},
            "documented_problems": [], "missing_information": [], "questions_for_authors": [],
            "recommendation": {"decision": "Major revision", "confidence": "Low",
                               "rationale": "No reliable assessment could be produced automatically; a default, "
                                            "low-confidence recommendation is given and should not be relied upon."},
        },
        "error": error,
    }


def review_paper(folder: Path, out_root: Path, make_llm, cfg: dict, log=print) -> dict:
    t0 = time.time()
    folder = Path(folder)
    out = out_root / folder.name
    out.mkdir(parents=True, exist_ok=True)
    repro = out / "repro"
    audit: list = []
    trace: list = []
    notes: list = []
    extract = None
    llm = make_llm()
    side: list = []  # stage-specific model instances (cascade); they share llm.usage for cost accounting
    pool = None

    def stage_llm(model):
        if not model or model == getattr(llm, "model", None):
            return llm
        x = make_llm(model, llm.usage)
        side.append(x)
        return x

    try:
        log(f"[{folder.name}] ingesting")
        b = load_paper(folder)
        bundle_text = bundle_for_prompt(b, cfg.get("max_profile_chars", 60_000))
        auto = run_text_checks(b)
        leads = number_audit(b) + quantifier_leads(b)
        signals = shared_resource_signals(b)
        resolver = CitationResolver(b, repro)
        system = prompts.SYSTEM
        bundle_block = {"type": "text", "text": bundle_text, "cache_control": {"type": "ephemeral"}}

        # ---- stage 1: claims
        log(f"[{b.paper_id}] stage 1: extracting claims ({len(bundle_text):,} chars of context)")
        extract, convo = llm.structured(system, [bundle_block, {"type": "text", "text": prompts.EXTRACT_TASK.format(paper_id=b.paper_id)}],
                                        schemas.EXTRACT, "extract", effort=cfg.get("extract_effort"))
        extract, _ = _verify_with_repair(llm, extract, convo, resolver, schemas.EXTRACT, "extract", system, audit)
        claims = extract.get("claims", [])
        for i, c in enumerate(claims, start=1):  # normalise ids
            c["id"] = c.get("id") or f"C{i}"

        # ---- stage 2: reproduction agent + review
        claims_txt = "\n".join(f"{c['id']} [{c.get('importance', '')}]: {c['statement']} | reported: {c.get('reported_numbers', '')}"
                               f" | testable with: {c.get('testable_with_supplied_files', '')}" for c in claims)
        auto_txt = "\n".join(f"- {h['check']} ({h['severity']}): {h['detail']} | {h['citation']['source']} p.{h['citation']['page']}: "
                             f"\"{h['citation']['quote'][:200]}\"" for h in auto) or "- none flagged"
        files_txt = ", ".join(f"{f.rel_path} [{f.kind}]" for f in b.data_files) or "none"
        leads_txt = "\n".join(f"- {h['detail']} | cite: source={h['citation']['source']} page={h['citation']['page']}"
                              f"{' locator=' + h['citation'].get('locator', '') if h['citation'].get('locator') else ''} "
                              f"quote=\"{h['citation']['quote'][:160]}\"" for h in leads) or "- none"
        hunt_future = None
        if cfg.get("hunt_model"):  # independent error hunt by a second model, in parallel with the reproduction agent
            hunter = stage_llm(cfg["hunt_model"])
            pool = ThreadPoolExecutor(max_workers=1)
            hunt_future = pool.submit(hunter.structured, system, [
                {"type": "text", "text": bundle_text},
                {"type": "text", "text": prompts.HUNT_TASK.format(paper_id=b.paper_id, claims=claims_txt, leads=leads_txt,
                                                                  max_items=12)}],
                schemas.HUNT, "hunt", cfg.get("hunt_effort", "medium"))
        task = prompts.REVIEW_TASK.format(paper_id=b.paper_id, claims=claims_txt, auto_checks=auto_txt, files=files_txt, leads=leads_txt,
                                          max_steps=cfg.get("max_steps", 14))
        log(f"[{b.paper_id}] stage 2: reproduction agent (<= {cfg.get('max_steps', 14)} python steps)")
        sb = Sandbox(folder, repro, b.paper_id, timeout=cfg.get("step_timeout", 180))
        review, convo2 = llm.agent(system, [bundle_block, {"type": "text", "text": task}], schemas.REVIEW, sb, "review",
                                   max_steps=cfg.get("max_steps", 14), trace=trace)
        review, _ = _verify_with_repair(llm, review, convo2, resolver, schemas.REVIEW, "review", system, audit, tools=True)
        review = _postprocess(claims, review, notes)
        if hunt_future is not None:
            try:
                hunt, _ = hunt_future.result(timeout=1200)
                ha: list = []
                verify_citations(hunt, resolver, ha)
                audit.extend(ha)
                extra = [x for x in hunt.get("problems", []) if x.get("citations")]
                for x in extra:
                    x["found_by"] = "independent error hunt"
                review["documented_problems"] = review.get("documented_problems", []) + extra
                log(f"[{b.paper_id}] error hunt ({cfg['hunt_model']}): {len(extra)} problem(s) with verified citations")
            except Exception as e:  # the main review stands on its own
                notes.append(f"independent error hunt skipped ({type(e).__name__}: {str(e)[:120]})")
        if cfg.get("verify", True):
            review = verify_problems(stage_llm(cfg.get("verify_model")), b.paper_id, review, notes, log)
        review = calibrate_recommendation(claims, review, notes)

        # automated checks are traceable by construction, but verify them like everything else
        auto_verified = []
        for h in auto:
            r = resolver.resolve(h["citation"])
            if r.ok:
                h["citation"] = {"paper_id": b.paper_id, "source": r.source, "page": r.page, "section": r.section,
                                 "locator": r.locator, "quote": h["citation"]["quote"], "match": r.status}
                auto_verified.append(h)

        dossier = {"paper_id": b.paper_id, "summary": _limit_words(extract.get("summary", "")), "study": extract.get("study", {}),
                   "claims": claims, "corrections_or_errata": extract.get("corrections_or_errata", ""),
                   "review": review, "automated_checks": auto_verified, "shared_resource_signals": signals,
                   "files": [{"path": f.rel_path, "kind": f.kind, "sha256": f.sha256, "bytes": f.size} for f in b.data_files],
                   "reproduction_steps": trace, "postprocessing_notes": notes,
                   "number_leads": leads}
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        log(f"[{folder.name}] ERROR: {err}")
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        dossier = _fallback_dossier(folder.name, extract, err)
        dossier["reproduction_steps"] = trace
        dossier["shared_resource_signals"] = {}

    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    models_used: dict = {}
    for x in [llm] + side:
        for m, n in (getattr(x, "models_used", {}) or {}).items():
            models_used[m] = models_used.get(m, 0) + n
    n_ok = sum(1 for a in audit if a.get("ok"))
    n_bad = sum(1 for a in audit if a.get("ok") is False)
    dossier["run"] = {"seconds": round(time.time() - t0, 1), "usage": llm.usage.as_dict(),
                      "model": getattr(llm, "model", ""), "models_used": models_used,
                      "citations_verified": n_ok, "citations_rejected": n_bad}
    (out / "dossier.json").write_text(json.dumps(dossier, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "citation_audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "dossier.md").write_text(render_dossier(dossier), encoding="utf-8")
    log(f"[{folder.name}] done in {dossier['run']['seconds']}s, ${llm.usage.cost_usd:.3f}, "
        f"citations kept {n_ok} / rejected {n_bad}")
    return dossier


def refinalize_dossier(folder: Path, out_root: Path, log=print) -> dict | None:
    """Re-use an existing dossier.json (from an earlier run of this pipeline) without calling the model again:
    refresh the deterministic parts (resource signals, recommendation calibration) and re-render it.
    Returns None if there is no usable dossier (missing, or written by the error fallback)."""
    folder = Path(folder)
    out = out_root / folder.name
    path = out / "dossier.json"
    if not path.is_file():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    if d.get("error"):
        return None
    d["shared_resource_signals"] = shared_resource_signals(load_paper(folder))
    notes = d.setdefault("postprocessing_notes", [])
    d["review"] = calibrate_recommendation(d.get("claims", []), d.get("review", {}), notes)
    d["postprocessing_notes"] = list(dict.fromkeys(notes))
    path.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "dossier.md").write_text(render_dossier(d), encoding="utf-8")
    log(f"[{folder.name}] reused existing dossier (re-finalised deterministically)")
    return d
