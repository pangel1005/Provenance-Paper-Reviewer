"""Deterministic, model-free consistency checks on the paper text.

These run before the LLM and their results are handed to it as leads. Every
hit carries the PDF page and the exact text it was computed from, so the
findings are traceable by construction.

Checks:
  * percent      - "a/b (p%)" or "a of b (p%)": recompute p from a and b
  * ratio_ci     - OR/RR/HR with 95% CI: estimate inside CI, CI symmetric on log scale
  * p_from_ci    - ratio + CI + reported P: recompute P from the CI (normal approx.)
  * statcheck    - chi2 / t / F / z test statistic with P: recompute P
"""
from __future__ import annotations

import math
import re

from scipy import stats

from .ingest import PaperBundle, _LIG

NUM = r"(\d+(?:\.\d+)?)"
DASH = r"\s*(?:-|to|,|–|—|‑)\s*"


def _clean(s: str) -> str:
    for k, v in _LIG.items():
        s = s.replace(k, v)
    s = re.sub(r"(\w)-\n(\w)", r"\1\2", s)
    return re.sub(r"\s+", " ", s)


def _decimals(x: str) -> int:
    return len(x.split(".")[1]) if "." in x else 0


def _p_consistent(reported_op: str, reported: float, computed: float, p_dec: int) -> bool:
    tol = 0.5 * 10 ** (-p_dec) if p_dec else 0.005
    if reported_op in ("<", "≤"):
        return computed < reported + tol
    if reported_op in (">", "≥"):
        return computed > reported - tol
    return abs(computed - reported) <= tol + 0.15 * reported  # allow approximation slack


PCT_RE = re.compile(r"(?<![\d.])(\d{1,6})\s*(?:/|of|out of)\s*(\d{1,6})\s*(?:patients|participants|subjects|cases|tumors|samples|people|persons|individuals)?\s*\(\s*(\d{1,3}(?:\.\d+)?)\s*%\s*\)", re.I)
RATIO_WORDS = re.compile(r"\b(odds ratio|hazard ratio|relative risk|risk ratio|rate ratio|OR|HR|RR|IRR|aOR|aHR)\b", re.I)
CI_RES = [
    # 2.60 (95% CI, 1.68 to 4.02)   |  2.60 [95% CI 1.68-4.02]
    re.compile(r"(?<![\d.])" + NUM + r"\s*[(\[]\s*95\s*(?:%|percent|per cent)\s*(?:CI|confidence interval)[,:]?\s*" + NUM + DASH + NUM + r"\s*(?=[)\];,])", re.I),
    # OR, 2.60; 95% CI, 1.68 to 4.02  |  OR = 2.60, 95% CI: 1.68-4.02
    re.compile(r"\b(?:OR|HR|RR|odds ratio|hazard ratio|relative risk)\s*[,=:]?\s*" + NUM + r"\s*[;,]\s*95\s*(?:%|percent|per cent)\s*(?:CI|confidence interval)[,:]?\s*" + NUM + DASH + NUM, re.I),
]
PVAL_NEAR = re.compile(r"\bP\s*(=|<|>|≤|≥)\s*(0?\.\d+|\d(?:\.\d+)?\s*[x×]\s*10\s*[-−]\s*\d+)", re.I)
STAT_RE = [
    ("chi2", re.compile(r"(?:χ2|χ\^?2|chi-?square[d]?)\s*(?:\(\s*(?:df\s*=\s*)?(\d+)(?:\s*,\s*N\s*=\s*\d+)?\s*\))?\s*=\s*" + NUM + r"[^P]{0,20}P\s*(=|<|>)\s*(0?\.\d+)", re.I)),
    ("t", re.compile(r"\bt\s*\(\s*(\d+(?:\.\d+)?)\s*\)\s*=\s*(-?\d+(?:\.\d+)?)[^P]{0,20}P\s*(=|<|>)\s*(0?\.\d+)", re.I)),
    ("F", re.compile(r"\bF\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)\s*=\s*" + NUM + r"[^P]{0,20}P\s*(=|<|>)\s*(0?\.\d+)", re.I)),
    ("z", re.compile(r"\b[zZ]\s*=\s*(-?\d+(?:\.\d+)?)[^P]{0,20}P\s*(=|<|>)\s*(0?\.\d+)", re.I)),
]


def _pval(txt: str) -> float | None:
    txt = txt.replace("×", "x").replace("−", "-").replace(" ", "")
    m = re.match(r"(\d(?:\.\d+)?)x10-(\d+)", txt)
    if m:
        return float(m.group(1)) * 10 ** -int(m.group(2))
    try:
        return float(txt)
    except ValueError:
        return None


def run_text_checks(b: PaperBundle) -> list[dict]:
    out: list[dict] = []
    for doc in b.all_pdfs():
        for pno, raw in enumerate(doc.pages, start=1):
            t = _clean(raw)

            for m in PCT_RE.finditer(t):
                a, n, p = int(m.group(1)), int(m.group(2)), m.group(3)
                if n == 0 or a > n:
                    continue
                calc = 100 * a / n
                d = _decimals(p)
                tol = 0.5 * 10 ** (-d) + 1e-9
                # accept either rounding or truncation, as authors use both
                ok = abs(calc - float(p)) <= tol or math.floor(calc * 10 ** d) / 10 ** d == float(p)
                if not ok:
                    out.append(_hit("percent", doc.rel_path, pno, m.group(0),
                                    f"{a}/{n} = {calc:.{max(d, 1) + 1}f}%, reported {p}%", "inconsistent"))

            for m in (m for rx in CI_RES for m in rx.finditer(t)):
                est, lo, hi = (float(m.group(i)) for i in (1, 2, 3))
                quote = m.group(0)
                if not (lo < hi) or est <= 0:
                    continue
                before = t[max(0, m.start() - 120): m.start()]
                before = re.split(r"[.;]\s+(?=[A-Z])", before)[-1]  # stay inside the same sentence/clause
                is_ratio = bool(RATIO_WORDS.search(before + m.group(0)))
                if not (lo - 1e-9 <= est <= hi + 1e-9):
                    out.append(_hit("ratio_ci", doc.rel_path, pno, quote,
                                    f"point estimate {est} lies outside its 95% CI {lo}-{hi}", "inconsistent"))
                    continue
                if not is_ratio or lo <= 0:
                    continue
                # log-symmetry: allow rounding of the printed values
                d = max(_decimals(m.group(2)), _decimals(m.group(3)), 1)
                r = 0.5 * 10 ** (-d)
                re_ = 0.5 * 10 ** (-max(_decimals(m.group(1)), 1))
                asym_min = float("inf")
                for de in (-re_, 0, re_):
                    for dl in (-r, 0, r):
                        for dh in (-r, 0, r):
                            e2, l2, h2 = est + de, lo + dl, hi + dh
                            if l2 <= 0 or not (l2 < e2 < h2):
                                continue
                            a1, a2 = math.log(e2 / l2), math.log(h2 / e2)
                            asym_min = min(asym_min, max(a1, a2) / min(a1, a2))
                if asym_min != float("inf") and asym_min > 1.5:
                    out.append(_hit("ratio_ci", doc.rel_path, pno, quote,
                                    f"95% CI is asymmetric on the log scale (min. ratio {asym_min:.2f} after allowing for rounding); "
                                    f"estimate or a bound may be misreported", "warning"))
                # P from CI, if a P value follows closely
                tail = t[m.end(): m.end() + 60]
                pm = PVAL_NEAR.search(tail)
                if pm:
                    pv = _pval(pm.group(2))
                    se = (math.log(hi) - math.log(lo)) / (2 * 1.96)
                    if pv is not None and se > 0:
                        z = abs(math.log(est)) / se
                        pc = 2 * (1 - stats.norm.cdf(z))
                        if not _p_consistent(pm.group(1), pv, pc, _decimals(pm.group(2).split("x")[0]) if "x" not in pm.group(2) else 0):
                            out.append(_hit("p_from_ci", doc.rel_path, pno, quote + tail[: pm.end()],
                                            f"P recomputed from the CI ≈ {pc:.3g}, reported P {pm.group(1)} {pm.group(2)}", "warning"))

            for kind, rx in STAT_RE:
                for m in rx.finditer(t):
                    try:
                        if kind == "chi2":
                            df = int(m.group(1)) if m.group(1) else 1
                            val, op, p = float(m.group(2)), m.group(3), m.group(4)
                            pc = stats.chi2.sf(val, df)
                        elif kind == "t":
                            df, val, op, p = float(m.group(1)), float(m.group(2)), m.group(3), m.group(4)
                            pc = 2 * stats.t.sf(abs(val), df)
                        elif kind == "F":
                            d1, d2, val, op, p = int(m.group(1)), int(m.group(2)), float(m.group(3)), m.group(4), m.group(5)
                            pc = stats.f.sf(val, d1, d2)
                        else:
                            val, op, p = float(m.group(1)), m.group(2), m.group(3)
                            pc = 2 * stats.norm.sf(abs(val))
                    except (ValueError, TypeError):
                        continue
                    if not _p_consistent(op, float(p), pc, _decimals(p)):
                        out.append(_hit("statcheck", doc.rel_path, pno, m.group(0),
                                        f"{kind} test: recomputed P ≈ {pc:.3g}, reported P {op} {p}", "inconsistent"))
    return out


def _hit(check: str, src: str, page: int, quote: str, detail: str, severity: str) -> dict:
    return {"check": check, "severity": severity, "detail": detail,
            "citation": {"source": src, "page": page, "quote": quote.strip()[:300]}}


def _term_location(b: PaperBundle, rx: str) -> dict | None:
    """Where a resource name is mentioned: prefer the body (page >= 2) over the title page/affiliations."""
    hits = []
    for doc in b.all_pdfs():
        for pno, raw in enumerate(doc.pages, start=1):
            t = _clean(raw)
            m = re.search(rx, t, re.I)
            if m:
                words_before = t[:m.start()].split()[-10:]
                words_after = t[m.end():].split()[:10]
                quote = " ".join(words_before + [m.group(0)] + words_after)
                hits.append((doc is not b.main_pdf, pno < 2, pno, {"source": doc.rel_path, "page": pno, "locator": "",
                                                                     "quote": quote}))
    if not hits:
        return None
    hits.sort(key=lambda h: (h[0], h[1], h[2]))
    return hits[0][3]


COHORTS = ["Framingham", "ROSMAP", "Religious Orders Study", "Rush Memory and Aging", "TCGA", "The Cancer Genome Atlas",
           "UK Biobank", "ARIC", "Nurses' Health Study", "Health Professionals Follow-up", "Women's Health Initiative",
           "NHANES", "MESA", "Rotterdam", "Botnia", "DIAGRAM", "WTCCC", "GTEx", "ENCODE", "1000 Genomes",
           "HapMap", "ADNI", "COSMIC", "Allen Brain", "CARDIA", "Jackson Heart", "Malmö", "deCODE"]


def shared_resource_signals(b: PaperBundle) -> dict:
    """Cohort / repository identifiers mentioned in the paper (for the cross-paper summary), with one location each."""
    text = " ".join(_clean(p) for d in b.all_pdfs() for p in d.pages)
    pats = {
        "dbGaP": r"phs\d{6}(?:\.v\d+\.p\d+)?", "GEO": r"\bGSE\d{3,}", "Synapse": r"\bsyn\d{6,}",
        "SRA/ENA": r"\b(?:SRP|PRJNA|PRJEB|ERP)\d{4,}", "ArrayExpress": r"E-[A-Z]{4}-\d+",
        "ClinicalTrials": r"\bNCT\d{8}", "DOI": r"\b10\.\d{4,9}/[^\s\"<>]+",
    }
    found = {k: sorted(set(re.findall(v, text)))[:30] for k, v in pats.items()}
    found = {k: v for k, v in found.items() if v}
    found["cohorts_or_resources"] = [c for c in COHORTS if re.search(r"\b" + re.escape(c) + r"\b", text, re.I)]
    locs = {}
    for c in found["cohorts_or_resources"]:
        locs[c] = _term_location(b, r"\b" + re.escape(c) + r"\b")
    for k, vals in found.items():
        if k in ("cohorts_or_resources", "DOI"):
            continue
        for v in vals:
            locs[f"{k} {v}"] = _term_location(b, re.escape(v))
    found["locations"] = {k: v for k, v in locs.items() if v}
    found["data_file_sha256"] = {f.rel_path: f.sha256 for f in b.data_files}
    return found
