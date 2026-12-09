"""Per-paper review pipeline: ingest -> deterministic checks -> [claim extraction | two error-hunt calls |
reproduction agent], all concurrent -> citation verification (+1 patch repair) -> second referee -> calibrated
post-processing -> dossier files."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import prompts, schemas
from .checks import number_audit, quantifier_leads, run_text_checks, shared_resource_signals
from .resources import cited_resources
from .resources import prompt_block as resources_prompt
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
    """Verify citations; if some fail or findings have none, ask the model once for replacement citations (a small
    patch, not the whole answer again) and add those that verify."""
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
    audit.extend(a1)
    try:  # patch-style repair: the model returns only the replacement citations, not the whole answer again
        patch, _ = llm.continue_structured(system, convo, prompts.REPAIR_PATCH_TASK.format(failures=lines),
                                           schemas.REPAIR_PATCH, stage + "_repair", tools=[1] if tools else None,
                                           effort=effort)
    except Exception as e:  # repair is best-effort
        audit.append({"where": stage, "repair_error": str(e)[:300]})
        return first, convo
    added = 0
    for fix in patch.get("fixes", []) or []:
        target = _at_path(first, str(fix.get("where", "")))
        if not isinstance(target, dict):
            continue
        new = {"citations": list(fix.get("citations") or [])}
        added += verify_citations(new, resolver, audit, str(fix.get("where", "")))
        old = target.get("citations") or []
        seen = {(c.get("source"), c.get("page"), c.get("quote")) for c in old}
        target["citations"] = old + [c for c in new["citations"]
                                     if (c.get("source"), c.get("page"), c.get("quote")) not in seen]
    audit.append({"where": stage, "repair": f"patch added {added} verified citation(s) ({kept1} before)"})
    return first, convo


def _at_path(obj, path: str):
    """Follow a path such as 'evidence_check[2].evidence[0]' into nested dicts/lists; None if it does not exist."""
    for name, idx in re.findall(r"([A-Za-z_]\w*)|\[(\d+)\]", path.split(" (")[0]):
        try:
            obj = obj[name] if name else obj[int(idx)]
        except (KeyError, IndexError, TypeError):
            return None
    return obj


# fixed sentences the pipeline itself writes into a dossier, in the language of the review (prompts.LANG)
_ES = {
    "The review produced no evaluation for this claim.": "La revisión no evaluó esta afirmación.",
    "[Automatically downgraded: none of the cited evidence could be located verbatim in the supplied materials.] ":
        "[Rebajada automáticamente: ninguna de las pruebas citadas se encontró literalmente en los materiales.] ",
    "[Calibrated from 'Supported': the review documents {reason} affecting this claim.] ":
        "[Ajustada desde «respaldada»: la revisión documenta {reason} que afecta a esta afirmación.] ",
    "[Calibrated from '{cur}' to '{dec}' because the review documents {why}.] ":
        "[Ajustada de «{cur}» a «{dec}» porque la revisión documenta {why}.] ",
    "[Calibrated from '{cur}' to 'Minor revision': no critical problem, no contradicted primary claim and no failed "
    "reproduction of a primary claim; the documented problems call for revision, not for a major one.] ":
        "[Ajustada de «{cur}» a «Revisión menor»: no hay ningún problema crítico, ninguna afirmación principal "
        "contradicha ni ninguna reproducción fallida de una afirmación principal; los problemas documentados piden "
        "una revisión, no una revisión mayor.] ",
    "a major documented problem": "un problema grave",
    "a critical documented problem": "un problema crítico",
    "a failed reproduction": "una reproducción fallida",
    "a primary claim is not supported": "que una afirmación principal no está respaldada",
    "a claim is not supported": "que una afirmación no está respaldada",
    "a reproduction check failed": "que falló una comprobación de reproducción",
    "supported by the cited evidence": "respaldada por las pruebas citadas",
    "the evidence contradicts the claim": "las pruebas contradicen la afirmación",
    "partly supported, but {against}": "respaldada en parte, pero {against}",
    "cited evidence contradicts it": "una prueba citada la contradice",
    "a reproduction of it failed": "falló su reproducción",
    "the second referee found a problem that contradicts it": "el segundo revisor halló un problema que la contradice",
    "core supported; a major documented problem limits it": "lo esencial está respaldado; un problema grave documentado la limita",
    "core supported; part of the claim is overstated or not checkable":
        "lo esencial está respaldado; una parte está exagerada o no se puede comprobar",
    "the supplied materials do not allow a check": "los materiales aportados no permiten comprobarla",
    "The automated review could not be completed for this paper.": "La revisión automática de este artículo no pudo completarse.",
    "The automated evidence check failed for this paper; no verdict is given.":
        "La comprobación automática de las pruebas falló en este artículo; no se da veredicto.",
    "All data and code checks": "Todas las comprobaciones de datos y código",
    "No reliable assessment could be produced automatically; a default, low-confidence recommendation is given and "
    "should not be relied upon.": "No se pudo producir automáticamente una evaluación fiable; se da una recomendación "
                                  "por defecto, de confianza baja, en la que no conviene apoyarse.",
}
_DEC_ES = {"Accept": "Aceptar", "Minor revision": "Revisión menor", "Major revision": "Revisión mayor", "Reject": "Rechazar"}


def _t(text: str, **kw) -> str:
    """A fixed sentence in the review's language; English stays byte-for-byte what it always was."""
    if prompts.LANG == "es":
        text = _ES.get(text, text)
        kw = {k: _DEC_ES.get(v, v) if isinstance(v, str) else v for k, v in kw.items()}
    return text.format(**kw) if kw else text


def _postprocess(claims: list, review: dict, log_notes: list) -> dict:
    ids = [c["id"] for c in claims]
    ev = {e.get("claim_id"): e for e in review.get("evidence_check", [])}
    out_ev = []
    for cid in ids:
        e = ev.get(cid)
        if e is None:
            e = {"claim_id": cid, "verdict": "Cannot be assessed", "confidence": "Low",
                 "rationale": _t("The review produced no evaluation for this claim."), "evidence": []}
            log_notes.append(f"{cid}: no evaluation returned; set to Cannot be assessed")
        e["evidence"] = [x for x in e.get("evidence", []) if x.get("citations")]
        if not e["evidence"] and e.get("verdict") != "Cannot be assessed":
            log_notes.append(f"{cid}: verdict '{e.get('verdict')}' had no verifiable evidence; downgraded")
            e["rationale"] = (_t("[Automatically downgraded: none of the cited evidence could be located verbatim in the "
                                 "supplied materials.] ") + e.get("rationale", ""))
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


SEVERITY_RANK = {"minor": 0, "major": 1, "critical": 2}
_NUM = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?(?![\d\w])")


def _numbers(text: str) -> set:
    return {n.replace(",", "") for n in _NUM.findall(text or "")}


def _rounding_only(p: dict) -> bool:
    """The problem compares exactly two numbers, and the coarser one is the finer one rounded (4% and 4.1%;
    9.3 and 9.26). The rules call a difference explained by rounding alone minor."""
    # labels are not values: "Table 4", "Fig. 2", "p. 5", "C3", "step 02"
    text = re.sub(r"\b(?:Tables?|Fig(?:ure)?s?\.?|Extended Data Fig\.?|Supplementary|S|p|pp|page|step|row|column|line|"
                  r"lines|C|H|Section)\.?\s*S?\d+[A-Za-z]?\b", " ", p.get("problem", ""))
    vals = {(n.replace(",", ""), unit) for n, unit in re.findall(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)(?![\d\w])\s*(%?)", text)}
    nums = {n for n, _ in vals}
    if len(nums) != 2 or len({u for _, u in vals}) != 1:
        return False
    def places(n):
        return len(n.split(".")[1]) if "." in n else 0
    coarse, fine = sorted(nums, key=places)
    if places(coarse) >= places(fine):
        return False
    from decimal import ROUND_HALF_UP, Decimal
    return (Decimal(fine).quantize(Decimal(1).scaleb(-places(coarse)), rounding=ROUND_HALF_UP) == Decimal(coarse)
            and Decimal(fine) != Decimal(coarse))


def _same_problem(a: dict, b: dict) -> bool:
    """Two findings are one problem when they name a number in common and quote the same passage (six or more
    consecutive words in common): the main review and the error hunt often report the same thing twice."""
    def grams(x):
        out = set()
        for c in x.get("citations", []):
            w = re.findall(r"[\w.,%]+", (c.get("quote") or "").lower())
            out |= {" ".join(w[i:i + 6]) for i in range(len(w) - 5)}
        return out
    shared = {n for n in _numbers(a.get("problem", "")) & _numbers(b.get("problem", "")) if len(n.replace(".", "")) >= 2}
    return bool(shared) and bool(grams(a) & grams(b))


def tidy_problems(review: dict, log_notes: list) -> dict:
    """Deterministic clean-up after the second referee: merge findings that report the same problem (the most
    severe copy stays, with the citations of both), and lower to minor a problem explained by rounding alone."""
    kept: list = []
    for p in review.get("documented_problems", []):
        twin = next((k for k in kept if _same_problem(k, p)), None)
        if twin is None:
            kept.append(p)
            continue
        keep, drop = (p, twin) if SEVERITY_RANK.get(p.get("severity"), 0) > SEVERITY_RANK.get(twin.get("severity"), 0) else (twin, p)
        quotes = {c.get("quote") for c in keep.get("citations", [])}
        keep["citations"] = keep.get("citations", []) + [c for c in drop.get("citations", []) if c.get("quote") not in quotes]
        for k in ("claim_ids", "contradicts_claims"):
            if keep.get(k) or drop.get(k):
                keep[k] = list(dict.fromkeys((keep.get(k) or []) + (drop.get(k) or [])))
        kept[kept.index(twin)] = keep
        log_notes.append(f"problem merged with the same problem reported twice: {drop.get('problem', '')[:90]}")
    for p in kept:
        if p.get("severity") in ("major", "critical") and _rounding_only(p):
            log_notes.append(f"problem severity {p.get('severity')} -> minor (a difference explained by rounding alone): "
                             f"{p.get('problem', '')[:80]}")
            p["severity"] = "minor"
    review["documented_problems"] = kept
    return review


DECISION_ORDER = ["Accept", "Minor revision", "Major revision", "Reject"]


def verify_problems(llm, paper_id: str, review: dict, log_notes: list, log=print, design: str = "",
                    claims: list | None = None) -> dict:
    """Independent second referee: sees each documented problem with only its (already verified) quotes and
    confirms it, lowers its severity, or rejects it. One small call; cuts false alarms and fixes severities.
    With `claims` (--link-claims) it also says which claims each kept problem bears on and whether it contradicts
    one; the error hunt runs before the claims exist, so its problems are otherwise not tied to any claim."""
    probs = review.get("documented_problems", [])
    if not probs:
        return review
    lines = []
    for i, p in enumerate(probs):
        q = "\n".join(f"    [{c.get('source', '')} p.{c.get('page', 0)} {c.get('locator', '')}] \"{c.get('quote', '')}\""
                      for c in p.get("citations", []))
        lines.append(f"#{i} ({p.get('severity', '')}, {p.get('category', '')}) {p.get('problem', '')}\n{q}")
    task = prompts.VERIFY_TASK.format(paper_id=paper_id, design=design or "(not available)", items="\n\n".join(lines))
    known = {c["id"] for c in claims or []}
    if known:
        task += prompts.VERIFY_LINK_NOTE.format(claims="\n".join(f"{c['id']}: {c.get('statement', '')}" for c in claims))
    try:
        out, _ = llm.structured(prompts.VERIFY_SYSTEM, [{"type": "text", "text": task}],
                                schemas.VERIFY_LINKED if known else schemas.VERIFY, "verify", effort="medium")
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
        if v.get("verdict") == "duplicate" and not _has_kept_twin(i, p, probs, by_idx):
            v = dict(v, verdict="confirmed")  # its twin was dropped too (or is not on the list): one copy stays
        if v.get("verdict") in ("not_shown", "duplicate"):
            log_notes.append(f"problem dropped by verifier ({v.get('verdict')}): {p.get('problem', '')[:90]} "
                             f"({v.get('reason', '')[:120]})")
            continue
        new = v.get("severity")
        if new in ("critical", "major", "minor") and new != p.get("severity"):
            log_notes.append(f"problem severity {p.get('severity')} -> {new} by verifier: {p.get('problem', '')[:80]}")
            p["severity"] = new
        p["verification"] = {"verdict": v.get("verdict"), "reason": v.get("reason", "")}
        if known:
            linked = [c for c in v.get("claim_ids") or [] if c in known]
            p["claim_ids"] = list(dict.fromkeys((p.get("claim_ids") or []) + linked))
            if v.get("contradicts_claim") and linked:
                p["contradicts_claims"] = linked
        kept.append(p)
    review["documented_problems"] = kept
    log(f"[{paper_id}] verifier: {len(kept)}/{len(probs)} problems kept")
    return review


def calibrate_recommendation(claims: list, review: dict, log_notes: list) -> dict:
    """Deterministic bounds on the recommendation so it follows the review's own findings.

    floor:   critical problem, or a primary claim Not supported  -> at least Major revision
             major problem, any claim Not supported, or a failed reproduction -> at least Minor revision
    ceiling: Major revision / Reject need strong evidence - a critical problem, a primary claim labelled
             Contradicted, or a failed reproduction of a primary claim; otherwise at most Minor revision
             (measured on 141 saved reviews: the model's own decision was Major revision for 86% of the unmodified
             papers and 96% of the planted copies, while a Contradicted primary claim occurred in 52% vs 94%)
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
            e["rationale"] = (_t("[Calibrated from 'Supported': the review documents {reason} affecting this claim.] ",
                                 reason=_t(reason)) + e.get("rationale", ""))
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
        rec["rationale"] = (_t("[Calibrated from '{cur}' to '{dec}' because the review documents {why}.] ", cur=cur,
                               dec=rec["decision"], why=", ".join(_t(w) for w in why)) + rec.get("rationale", ""))
        log_notes.append(f"recommendation raised from {cur} to {rec['decision']} ({'; '.join(why)})")
    n_ca = sum(1 for e in ev if e.get("verdict") == "Cannot be assessed")
    if ev and n_ca / len(ev) >= 1 / 3 and rec.get("confidence") == "High":
        rec["confidence"] = "Medium"
        log_notes.append(f"recommendation confidence capped at Medium ({n_ca}/{len(ev)} claims cannot be assessed)")
    assign_rubric_labels(review)
    _ceiling(claims, review, log_notes)
    return review


def _ceiling(claims: list, review: dict, log_notes: list) -> None:
    """Major revision or Reject only with strong evidence (see calibrate_recommendation)."""
    rec = review.get("recommendation", {})
    cur = rec.get("decision")
    if cur not in ("Major revision", "Reject"):
        return
    primary = {c["id"] for c in claims if c.get("importance") == "primary"} or {c["id"] for c in claims}
    why = []
    if any(p.get("severity") == "critical" for p in review.get("documented_problems", [])):
        why.append("a critical documented problem")
    if any(e.get("label") == "Contradicted" and e.get("claim_id") in primary for e in review.get("evidence_check", [])):
        why.append("a primary claim is contradicted")
    if any(set(x.get("claim_ids") or []) & primary for x in review.get("data_code_check", {}).get("failed", []) or []
           if any(str(c.get("source", "")).startswith("repro/") for c in x.get("citations") or [])):
        why.append("a reproduction of a primary claim failed")
    if why:
        return
    rec["decision"] = "Minor revision"
    rec["rationale"] = (_t("[Calibrated from '{cur}' to 'Minor revision': no critical problem, no contradicted primary "
                           "claim and no failed reproduction of a primary claim; the documented problems call for "
                           "revision, not for a major one.] ", cur=cur) + rec.get("rationale", ""))
    log_notes.append(f"recommendation lowered from {cur} to Minor revision (no strong evidence against a primary claim)")


RUBRIC_LABELS = ("Verified", "Contradicted", "Cannot be assessed")


def assign_rubric_labels(review: dict) -> dict:
    """Map each four-level verdict to the judging rubric's three labels, deterministically:

    Supported -> Verified; Not supported -> Contradicted; Cannot be assessed -> Cannot be assessed;
    Partially supported -> Contradicted only when something directly contradicts the claim: cited evidence the model
    marked "contradicts", a failed reproduction of it, or a critical documented problem tied to it. Otherwise
    Verified, with the caveat in `label_basis` (a major problem tied to a claim is often about a side number -
    a table row, a denominator - not the claim itself; on the starter papers that rule over-called Contradicted).
    The four-level verdict stays in `verdict`."""
    probs = review.get("documented_problems", [])
    critical = {cid for p in probs if p.get("severity") == "critical" for cid in (p.get("claim_ids") or [])}
    # --link-claims: the second referee judged that a major/critical problem contradicts the claim as stated
    referee = {cid for p in probs if p.get("severity") in ("major", "critical")
               for cid in (p.get("contradicts_claims") or [])}
    major = {cid for p in probs if p.get("severity") == "major" for cid in (p.get("claim_ids") or [])}
    # a failed check counts against a claim only if it is a real recomputation: one that cites a reproduction output
    failed = {cid for x in review.get("data_code_check", {}).get("failed", []) or []
              if any(str(c.get("source", "")).startswith("repro/") for c in x.get("citations") or [])
              for cid in (x.get("claim_ids") or [])}
    for e in review.get("evidence_check", []):
        v, cid = e.get("verdict"), e.get("claim_id")
        if v == "Supported":
            e["label"], e["label_basis"] = "Verified", _t("supported by the cited evidence")
        elif v == "Not supported":
            e["label"], e["label_basis"] = "Contradicted", _t("the evidence contradicts the claim")
        elif v == "Partially supported":
            against = ("cited evidence contradicts it" if any(x.get("effect") == "contradicts" for x in e.get("evidence", []))
                       else "a reproduction of it failed" if cid in failed
                       else "a critical documented problem" if cid in critical
                       else "the second referee found a problem that contradicts it" if cid in referee else "")
            if against:
                e["label"], e["label_basis"] = "Contradicted", _t("partly supported, but {against}", against=_t(against))
            else:
                e["label"] = "Verified"
                e["label_basis"] = _t("core supported; a major documented problem limits it" if cid in major
                                      else "core supported; part of the claim is overstated or not checkable")
        else:
            e["label"], e["label_basis"] = "Cannot be assessed", _t("the supplied materials do not allow a check")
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
        "summary": (extract or {}).get("summary", _t("The automated review could not be completed for this paper.")),
        "study": (extract or {}).get("study", {}),
        "claims": claims,
        "review": {
            "evidence_check": [{"claim_id": c["id"], "verdict": "Cannot be assessed", "confidence": "Low",
                                "rationale": _t("The automated evidence check failed for this paper; no verdict is given."),
                                "evidence": []} for c in claims],
            "data_code_check": {"verified": [], "failed": [], "not_run": [
                {"description": _t("All data and code checks"), "reason": f"pipeline error: {error[:300]}", "citations": []}]},
            "documented_problems": [], "missing_information": [], "questions_for_authors": [],
            "recommendation": {"decision": "Major revision", "confidence": "Low",
                               "rationale": _t("No reliable assessment could be produced automatically; a default, "
                                               "low-confidence recommendation is given and should not be relied upon.")},
        },
        "error": error,
    }


@dataclass
class _Paper:
    """Everything derived deterministically from one paper folder before any model call."""
    bundle: object
    bundle_block: dict
    auto: list
    leads: list
    leads_txt: str
    signals: dict
    resolver: CitationResolver
    resources: list


def text_layer_warning(bundle) -> str:
    """A warning when the main PDF has (almost) no text layer - a scanned paper. Its text cannot be read or quoted,
    so citations into it cannot be verified (no OCR engine is used). Same threshold as `run_review.py --check`."""
    doc = getattr(bundle, "main_pdf", None)
    pages = list(getattr(doc, "pages", []) or [])
    if not pages:
        return ""
    chars = sum(len(t.strip()) for t in pages)
    empty = sum(1 for t in pages if len(t.strip()) < 50)
    if chars / len(pages) >= 300 and empty / len(pages) < 0.5:
        return ""
    return (f"the main PDF has little or no text layer ({empty} of {len(pages)} pages without text, "
            f"{chars // len(pages)} characters per page): probably a scanned document. No OCR is applied, so its "
            "content cannot be quoted and claims that depend on it are likely 'Cannot be assessed'.")


def _prepare(folder: Path, repro: Path, cfg: dict) -> _Paper:
    b = load_paper(folder)
    leads = number_audit(b) + quantifier_leads(b)
    leads_txt = "\n".join(f"- {h['detail']} | cite: source={h['citation']['source']} page={h['citation']['page']}"
                          f"{' locator=' + h['citation'].get('locator', '') if h['citation'].get('locator') else ''} "
                          f"quote=\"{h['citation']['quote'][:160]}\"" for h in leads) or "- none"
    text = bundle_for_prompt(b, cfg.get("max_profile_chars", 60_000))
    try:  # rule 5(a)(ii): what the paper itself cites, and whether the folder holds it (offline, no model call)
        res = cited_resources(b)
    except Exception:
        res = []
    if res:
        text += "\n\n" + resources_prompt(res)
    return _Paper(bundle=b, bundle_block={"type": "text", "text": text, "cache_control": {"type": "ephemeral"}},
                  auto=run_text_checks(b), leads=leads, leads_txt=leads_txt, signals=shared_resource_signals(b),
                  resolver=CitationResolver(b, repro), resources=res)


def _hunt_models(cfg: dict, default: str) -> dict:
    """--hunt-model: one model for both hunt calls, or 'numbers=m1,wording=m2' for a model per call."""
    hm = cfg.get("hunt_model")
    if not hm:
        return {}
    per = dict(x.split("=", 1) for x in hm.split(",")) if "=" in hm else {}
    return {name: per.get(name, default) if per else hm for name in prompts.HUNT_FOCI}


def _start_hunts(p: _Paper, cfg: dict, stage_llm, default_model: str, pool) -> list:
    """Independent error hunt: two short focused calls (numbers, wording) that need only the bundle, so they start
    right after ingest and run alongside everything else."""
    futures = []
    first: dict = {}  # model -> Event set when that model's first hunt has begun responding
    for name, model in _hunt_models(cfg, default_model).items():
        task = prompts.HUNT_TASK.format(paper_id=p.bundle.paper_id, focus_name=name, focus=prompts.HUNT_FOCI[name],
                                        leads=p.leads_txt, max_items=cfg.get("hunt_items", 8))
        x = stage_llm(model)
        args = (prompts.SYSTEM, [p.bundle_block, {"type": "text", "text": task}], schemas.HUNT, f"hunt_{name}",
                cfg.get("hunt_effort", "medium"))
        if not getattr(x, "supports_started_signal", False):
            futures.append(pool.submit(x.structured, *args))
        elif model not in first:  # the first hunt writes the paper prefix to the prompt cache
            first[model] = threading.Event()
            futures.append(pool.submit(x.structured, *args, started=first[model]))
        else:  # same model, same prefix: start once the first has begun, and read the cache instead of writing it
            futures.append(pool.submit(_after, first[model], x.structured, *args))
    return futures


def _after(event, fn, *args, timeout: float = 30.0):
    event.wait(timeout)
    return fn(*args)


def _extract_claims(llm, p: _Paper, cfg: dict, audit: list) -> dict:
    extract, convo = llm.structured(prompts.SYSTEM, [p.bundle_block, {"type": "text", "text": prompts.EXTRACT_TASK.format(
        paper_id=p.bundle.paper_id)}], schemas.EXTRACT, "extract", effort=cfg.get("extract_effort"))
    extract, _ = _verify_with_repair(llm, extract, convo, p.resolver, schemas.EXTRACT, "extract", prompts.SYSTEM, audit)
    for i, c in enumerate(extract.get("claims", []), start=1):  # normalise ids
        c["id"] = c.get("id") or f"C{i}"
    return extract


def _claims_text(claims: list) -> str:
    return "\n".join(f"{c['id']} [{c.get('importance', '')}]: {c.get('statement', '')} | reported: "
                     f"{c.get('reported_numbers', '')} | testable with: {c.get('testable_with_supplied_files', '')}"
                     for c in claims)


def _review_with_agent(llm, p: _Paper, cfg: dict, folder: Path, repro: Path, trace: list, audit: list,
                       extract_future) -> tuple[dict, dict]:
    """Reproduction agent + review JSON. With a Claude client the agent starts before the claims exist: they are
    handed over in its first tool result (the extraction runs in parallel); otherwise it waits for them."""
    b = p.bundle
    late = getattr(llm, "supports_late_context", False)
    if late:
        claims_txt = ("(being extracted by a parallel call; the list with the claim ids is added to your first tool "
                      "result - start re-running the paper's key analyses now)")
    else:
        claims_txt = _claims_text(extract_future.result().get("claims", []))
    auto_txt = "\n".join(f"- {h['check']} ({h['severity']}): {h['detail']} | {h['citation']['source']} "
                         f"p.{h['citation']['page']}: \"{h['citation']['quote'][:200]}\"" for h in p.auto) or "- none flagged"
    files_txt = ", ".join(f"{f.rel_path} [{f.kind}]" for f in b.data_files) or "none"
    task = prompts.REVIEW_TASK.format(paper_id=b.paper_id, claims=claims_txt, auto_checks=auto_txt, files=files_txt,
                                      leads=p.leads_txt, max_steps=cfg.get("max_steps", 8))

    def claims_message():
        claims = extract_future.result().get("claims", [])
        return "Main claims (extracted in parallel; use exactly these ids in evidence_check):\n" + _claims_text(claims)

    sb = Sandbox(folder, repro, b.paper_id, timeout=cfg.get("step_timeout", 180))
    kwargs = {"late_context": claims_message} if late else {}
    if getattr(llm, "supports_split_final", False) and cfg.get("split_final", True):
        kwargs["final_parts"] = schemas.REVIEW_PARTS
    review, convo = llm.agent(prompts.SYSTEM, [p.bundle_block, {"type": "text", "text": task}], schemas.REVIEW, sb,
                              "review", max_steps=cfg.get("max_steps", 8), trace=trace, **kwargs)
    review, _ = _verify_with_repair(llm, review, convo, p.resolver, schemas.REVIEW, "review", prompts.SYSTEM, audit,
                                    tools=True)
    return review, extract_future.result()


def _has_kept_twin(i: int, p: dict, probs: list, by_idx: dict) -> bool:
    """A problem the referee calls a duplicate is dropped only while a copy of it stays. Its copies are the problems
    that share a quoted passage with it or most of its wording. If a copy is kept, this one goes. If its only copies
    are themselves called duplicates (two findings each named the copy of the other), the first of them stays."""
    def verdict(j):
        return (by_idx.get(j) or {}).get("verdict")
    def quotes(x):
        return {" ".join((c.get("quote") or "").split()).lower() for c in x.get("citations", [])} - {""}
    def words(x):
        return set(re.findall(r"[a-z]{4,}", (x.get("problem") or "").lower()))
    q, w = quotes(p), words(p)
    def alike(x):
        wx = words(x)
        return bool(q & quotes(x)) or (len(w & wx) >= 0.4 * max(1, min(len(w), len(wx))) and len(w & wx) >= 3)
    twins = [j for j in range(len(probs)) if j != i and alike(probs[j])]
    if any(verdict(j) not in ("not_shown", "duplicate") for j in twins):
        return True
    dups = [j for j in twins if verdict(j) == "duplicate"]
    return min(dups) < i if dups else True


def _merge_hunts(review: dict, futures: list, p: _Paper, audit: list, notes: list) -> int:
    extra = []
    for fut in futures:
        try:
            hunt, _ = fut.result(timeout=1200)
            verify_citations(hunt, p.resolver, audit)
            extra += [x for x in hunt.get("problems", []) if x.get("citations")]
        except Exception as e:  # the main review stands on its own
            notes.append(f"independent error hunt part skipped ({type(e).__name__}: {str(e)[:120]})")
    for x in extra:
        x["found_by"] = "independent error hunt"
        # the hunt runs before the claims are extracted and never sees them: any claim id it writes is invented.
        # Problems are tied to claims only by the second referee (--link-claims), against the real list.
        x["claim_ids"] = []
    review["documented_problems"] = review.get("documented_problems", []) + extra
    return len(extra)


def _design_text(extract: dict) -> str:
    study = extract.get("study", {}) or {}
    return "; ".join(f"{k}: {v if isinstance(v, str) else ', '.join(map(str, v))}" for k, v in study.items() if v)


def _verified_auto_checks(p: _Paper) -> list:
    """Automated checks are traceable by construction, but verify them like everything else."""
    out = []
    for h in p.auto:
        r = p.resolver.resolve(h["citation"])
        if r.ok:
            h["citation"] = {"paper_id": p.bundle.paper_id, "source": r.source, "page": r.page, "section": r.section,
                             "locator": r.locator, "quote": h["citation"]["quote"], "match": r.status}
            out.append(h)
    return out


def _verified_resources(p: _Paper) -> list:
    """Each cited resource keeps the place where the paper names it only if that place verifies like any citation."""
    out = []
    for x in p.resources:
        c = x.get("citation")
        r = p.resolver.resolve(c) if c else None
        x = dict(x, citation={"paper_id": p.bundle.paper_id, "source": r.source, "page": r.page, "section": r.section,
                              "locator": r.locator, "quote": c["quote"], "match": r.status} if r is not None and r.ok else None)
        out.append(x)
    return out


def review_paper(folder: Path, out_root: Path, make_llm, cfg: dict, log=print) -> dict:
    """Review one paper folder and write dossier.json / dossier.md / citation_audit.json / repro/.

    Timeline (calls on one line run concurrently):
      ingest -> [claim extraction | error hunt: numbers | error hunt: wording | reproduction agent]
             -> citation verification (+ patch repair) -> merge hunt -> second referee -> calibration -> files
    """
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
    pool = ThreadPoolExecutor(max_workers=4)

    def stage_llm(model):
        if not model or model == getattr(llm, "model", None):
            return llm
        x = make_llm(model, llm.usage)
        side.append(x)
        return x

    try:
        log(f"[{folder.name}] ingesting")
        p = _prepare(folder, repro, cfg)
        pid = p.bundle.paper_id
        scan_warning = text_layer_warning(p.bundle)
        if scan_warning:
            log(f"[{pid}] WARNING: {scan_warning}")
            notes.append(f"WARNING: {scan_warning}")
        log(f"[{pid}] extraction, error hunt and reproduction agent start in parallel "
            f"({len(p.bundle_block['text']):,} chars of context, <= {cfg.get('max_steps', 8)} python steps)")
        hunts = _start_hunts(p, cfg, stage_llm, getattr(llm, "model", ""), pool)
        extract_future = pool.submit(_extract_claims, llm, p, cfg, audit)
        review, extract = _review_with_agent(llm, p, cfg, folder, repro, trace, audit, extract_future)
        claims = extract.get("claims", [])
        review = _postprocess(claims, review, notes)
        if hunts:
            n = _merge_hunts(review, hunts, p, audit, notes)
            log(f"[{pid}] error hunt ({cfg['hunt_model']}): {n} problem(s) with verified citations")
        if cfg.get("verify", True):
            review = verify_problems(stage_llm(cfg.get("verify_model")), pid, review, notes, log,
                                     design=_design_text(extract), claims=claims if cfg.get("link_claims") else None)
        review = tidy_problems(review, notes)
        review = calibrate_recommendation(claims, review, notes)
        dossier = {"paper_id": pid, "summary": _limit_words(extract.get("summary", "")), "study": extract.get("study", {}),
                   "claims": claims, "corrections_or_errata": extract.get("corrections_or_errata", ""),
                   "review": review, "automated_checks": _verified_auto_checks(p), "shared_resource_signals": p.signals,
                   "cited_resources": _verified_resources(p),
                   "files": [{"path": f.rel_path, "kind": f.kind, "sha256": f.sha256, "bytes": f.size}
                             for f in p.bundle.data_files],
                   "reproduction_steps": trace, "postprocessing_notes": notes, "number_leads": p.leads,
                   "ingest_warnings": [scan_warning] if scan_warning else []}
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        log(f"[{folder.name}] ERROR: {err}")
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        if extract is None:  # the review failed after the extraction finished: keep its summary and claims
            try:
                fut = locals().get("extract_future")
                extract = fut.result(timeout=0) if fut is not None and fut.done() else None
            except Exception:
                extract = None
        dossier = _fallback_dossier(folder.name, extract, err)
        dossier["reproduction_steps"] = trace
        dossier["shared_resource_signals"] = {}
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
    _write_outputs(out, folder, dossier, audit, extract, trace, log)
    log(f"[{folder.name}] done in {dossier['run']['seconds']}s, ${llm.usage.cost_usd:.3f}, "
        f"citations kept {n_ok} / rejected {n_bad}")
    return dossier


def _write_whole(path: Path, text: str) -> None:
    """Write through a temporary file: a run stopped half-way never leaves a truncated dossier behind."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_outputs(out: Path, folder: Path, dossier: dict, audit: list, extract, trace: list, log) -> None:
    try:
        md = render_dossier(dossier)
    except Exception as e:  # a dossier must always be written: fall back rather than lose the paper
        log(f"[{folder.name}] ERROR rendering the dossier: {type(e).__name__}: {e}")
        (out / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
        run = dossier.get("run", {})
        dossier.clear()
        dossier.update(_fallback_dossier(folder.name, extract, f"rendering failed: {type(e).__name__}: {e}"))
        dossier.update({"run": run, "reproduction_steps": trace, "shared_resource_signals": {}})
        md = render_dossier(dossier)
    _write_whole(out / "dossier.json", json.dumps(dossier, indent=2, ensure_ascii=False))
    _write_whole(out / "citation_audit.json", json.dumps(audit, indent=2, ensure_ascii=False))
    _write_whole(out / "dossier.md", md)


def relocate_citations(d: dict, resolver: CitationResolver) -> int:
    """Find every PDF citation of a saved dossier again with the current reader: its page and section follow any
    fix to how the PDF is read. The quote is not changed, and one that is no longer found keeps its old location."""
    changed = 0

    def walk(x):
        nonlocal changed
        if isinstance(x, dict):
            if "quote" in x and str(x.get("source", "")).lower().endswith(".pdf"):
                r = resolver.resolve(x)
                if r.ok and (x.get("section"), x.get("page")) != (r.section, r.page):
                    x["section"], x["page"] = r.section, r.page
                    changed += 1
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(d)
    return changed


def refinalize_dossier(folder: Path, out_root: Path, log=print) -> dict | None:
    """Re-use an existing dossier.json (from an earlier run of this pipeline) without calling the model again:
    refresh the deterministic parts (resource signals, recommendation calibration) and re-render it.
    Returns None if there is no usable dossier (missing, or written by the error fallback)."""
    folder = Path(folder)
    out = out_root / folder.name
    path = out / "dossier.json"
    if not path.is_file():
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(d, dict) or d.get("error"):
            return None
        bundle = load_paper(folder)
        signals = shared_resource_signals(bundle)
    except Exception as e:  # a damaged dossier is not reused: the paper is reviewed again
        log(f"[{folder.name}] the saved dossier cannot be reused ({type(e).__name__}); reviewing the paper again")
        return None
    d["shared_resource_signals"] = signals
    notes = d.setdefault("postprocessing_notes", [])
    relocate_citations(d, CitationResolver(bundle, out / "repro"))
    d["review"] = tidy_problems(d.get("review", {}), notes)
    d["review"] = calibrate_recommendation(d.get("claims", []), d.get("review", {}), notes)
    d["postprocessing_notes"] = list(dict.fromkeys(notes))
    _write_whole(path, json.dumps(d, indent=2, ensure_ascii=False))
    (out / "dossier.md").write_text(render_dossier(d), encoding="utf-8")
    log(f"[{folder.name}] reused existing dossier (re-finalised deterministically)")
    return d


def write_fallback_dossier(folder: Path, out_root: Path, error: str) -> dict:
    """Last resort used by the runner if review_paper itself raised: every paper must have a dossier."""
    out = out_root / Path(folder).name
    out.mkdir(parents=True, exist_ok=True)
    d = _fallback_dossier(Path(folder).name, None, error)
    d.update({"reproduction_steps": [], "shared_resource_signals": {}, "run": {"seconds": 0, "usage": {}}})
    (out / "dossier.json").write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    (out / "dossier.md").write_text(render_dossier(d), encoding="utf-8")
    return d
