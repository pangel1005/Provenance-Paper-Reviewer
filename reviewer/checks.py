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


# ---------------------------------------------------------------- cross-document number audit (leads, not verdicts)
NUM_TOKEN = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(\s*%)?(?![\w])")
ABSTRACT_HEAD = re.compile(r"\b(abstr\s*act|summary)\b", re.I)


NUM_LOOSE = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(\s*%)?(?![\d])")  # OCR text: "in91age"


def _num_forms(tok: str, pct: bool = False) -> set:
    """Values of a token; a percentage also counts as its fraction (68.1 % ~ 0.681); 1,005 ~ 1005."""
    try:
        v = float(tok.replace(",", ""))
    except ValueError:
        return set()
    return {round(v, 6), round(v / 100, 6)} if pct else {round(v, 6)}


def _interesting(tok: str, pct: bool) -> bool:
    t = tok.replace(",", "")
    if "." in t:
        return True
    try:
        v = int(t)
    except ValueError:
        return False
    if 1900 <= v <= 2035:  # years
        return False
    return pct or v >= 10


def _corpus_values(texts: list[str]) -> set:
    vals = set()
    for t in texts:
        for m in NUM_LOOSE.finditer(t):
            vals |= _num_forms(m.group(1), bool(m.group(2)))
    return vals


def number_audit(b: PaperBundle, max_leads: int = 12) -> list[dict]:
    """Leads for the reviewer: numbers in the abstract that appear nowhere else in the paper or its files, and
    values in small data tables that appear nowhere in the paper text. Planted errors are typically exactly this:
    one number changed in one place. Many leads are legitimate (numbers only given once) - the model verifies."""
    from .locate import _load_sheets as read_tables  # cached reader

    leads: list[dict] = []
    if not b.main_pdf or not b.main_pdf.pages:
        return leads
    p1 = _clean(b.main_pdf.pages[0])
    m = ABSTRACT_HEAD.search(p1)
    start = m.end() if m else 0
    zone = p1[start:start + 2600]
    rest_texts = [p1[:start] + p1[start + 2600:]] + [_clean(p) for p in b.main_pdf.pages[1:]]
    rest_texts += [_clean(p) for d in b.other_pdfs for p in d.pages]
    table_texts = []
    for f in b.data_files:
        try:
            if f.kind in ("table", "rdata"):
                for df in read_tables(str(b.root / f.rel_path)).values():
                    if df.size <= 200_000:
                        table_texts.append(" ".join(map(str, df.fillna("").values.ravel().tolist())))
            elif f.searchable:
                table_texts.append(f.searchable[:2_000_000])
        except Exception:
            continue
    elsewhere = _corpus_values(rest_texts + table_texts)
    seen = set()
    for mm in NUM_TOKEN.finditer(zone):
        tok, pct = mm.group(1), bool(mm.group(2))
        if not _interesting(tok, pct) or tok in seen:
            continue
        seen.add(tok)
        if not (_num_forms(tok, pct) & elsewhere):
            a, z = max(0, mm.start() - 90), min(len(zone), mm.end() + 40)
            quote = zone[a:z].split(" ", 1)[-1].rsplit(" ", 1)[0] if z - a > 40 else zone[a:z]
            leads.append(_hit("abstract_number_unmatched", b.main_pdf.rel_path, 1, quote,
                              f"the abstract value {tok}{'%' if pct else ''} appears nowhere else in the paper, "
                              f"supplements or data files - check it against the body/tables", "lead"))
    pdf_vals = _corpus_values([_clean(p) for d in b.all_pdfs() for p in d.pages])
    for f in b.data_files:
        if f.kind != "table" or len(leads) >= max_leads * 2:
            continue
        try:
            sheets = read_tables(str(b.root / f.rel_path))
        except Exception:
            continue
        for name, df in sheets.items():
            if df.size > 400:
                continue
            df = df.fillna("")
            for r in range(df.shape[0]):
                for c in range(df.shape[1]):
                    cell = str(df.iat[r, c]).strip()
                    # model coefficients with many decimals are rarely printed in the paper: skip them
                    if (not re.fullmatch(r"-?\d{1,6}(?:\.\d{1,3})?", cell)  # no IDs / long coefficients
                            or not _interesting(cell.lstrip("-"), False)):
                        continue
                    if not (_num_forms(cell.lstrip("-")) & pdf_vals):
                        col = ""
                        i = c + 1
                        while i:
                            i, rem = divmod(i - 1, 26)
                            col = chr(65 + rem) + col
                        leads.append({"check": "data_value_not_in_paper", "severity": "lead",
                                      "detail": f"{f.rel_path} sheet '{name}' cell {col}{r + 1} = {cell} does not appear in "
                                                f"the paper text - check it against the matching table/figure",
                                      "citation": {"source": f.rel_path, "page": 0, "locator": f"sheet '{name}', cell {col}{r + 1}",
                                                   "quote": cell}})
    abstract = [x for x in leads if x["check"] == "abstract_number_unmatched"][:max_leads]
    data = [x for x in leads if x["check"] == "data_value_not_in_paper"][:max_leads]
    return abstract + data


QUANT_RE = re.compile(r"\b(nearly all|almost all|virtually all|the vast majority|the majority|most|predominantly|"
                      r"the large majority|consistently)\b", re.I)
QUANT_MIN = {"nearly all": 0.8, "almost all": 0.8, "virtually all": 0.8, "the vast majority": 0.75,
             "the large majority": 0.7, "the majority": 0.5, "most": 0.5, "predominantly": 0.5, "consistently": 0.8}
COUNT_RE = re.compile(r"(?<![\d.])(\d{1,5})\s*(?:of|/|out of)\s*(?:the\s+)?(\d{1,5})(?![\d.])")


def quantifier_leads(b: PaperBundle, max_leads: int = 8) -> list[dict]:
    """'nearly all / most ...' followed in the same sentence by a count a of b whose fraction is too small for the word."""
    out = []
    for doc in b.all_pdfs():
        for pno, raw in enumerate(doc.pages, start=1):
            t = _clean(raw)
            for sent in re.split(r"(?<=[.;])\s+(?=[A-Z(])", t):
                q = QUANT_RE.search(sent)
                if not q:
                    continue
                for m in COUNT_RE.finditer(sent, q.end()):  # only the first count after the quantifier
                    a, n = int(m.group(1)), int(m.group(2))
                    if n == 0 or a > n or m.start() - q.end() > 160:
                        break
                    need = QUANT_MIN[q.group(1).lower()]
                    if a / n < need:
                        s0 = max(0, q.start() - 40)
                        quote = sent[s0: m.end() + 20].strip()
                        out.append(_hit("quantifier_vs_count", doc.rel_path, pno, quote,
                                        f"'{q.group(1)}' but the count in the same sentence is {a}/{n} "
                                        f"({100 * a / n:.0f}%) - possible overstatement", "lead"))
                    break
    return out[:max_leads]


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
    # an acronym or a mixed-case name counts only as written ("DIAGRAM", "deCODE"): "flow diagram" and "genes encode"
    # are not cohorts. Plain names ("Framingham", "UK Biobank") match in any case.
    def cohort_re(c):
        exact = " " not in c and c != c.capitalize()
        return ("" if exact else "(?i)") + r"\b" + re.escape(c) + r"\b"
    found["cohorts_or_resources"] = [c for c in COHORTS if re.search(cohort_re(c), text)]
    locs = {}
    for c in found["cohorts_or_resources"]:
        locs[c] = _term_location(b, cohort_re(c))
    for k, vals in found.items():
        if k in ("cohorts_or_resources", "DOI"):
            continue
        for v in vals:
            locs[f"{k} {v}"] = _term_location(b, re.escape(v))
    found["locations"] = {k: v for k, v in locs.items() if v}
    found["data_file_sha256"] = {f.rel_path: f.sha256 for f in b.data_files}
    return found
