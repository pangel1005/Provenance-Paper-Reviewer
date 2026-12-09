"""Mechanical verification of every citation the model produces.

A citation is ``{source, page, locator, quote}``. We never trust the model's
page number or location: we search for the verbatim quote in the cited file
and *rewrite* the location from where it is actually found. Citations whose
quote cannot be found are removed and logged (a fabricated citation scores
zero, so dropping it is always better than keeping it).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .ingest import PaperBundle, PdfDoc, _LIG, _excel_col

ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…|\[\.\.\.\])\s*")
LABEL_RE = re.compile(r"\b(Extended Data Fig\.?|Supplementary Table|Supplementary Fig\.?|Table|Fig\.?|Figure)\s*(S?\d+)", re.I)


DECIMAL = re.compile(r"(?<=\d)\s?[.·]\s?(?=\d)")
NUMTOK = re.compile(r"\d+(?:\s?[.·]\s?\d+)*")


def compact(s: str) -> str:
    """Letters and digits only, lower case: a quote matches its source whatever the spacing, hyphenation or
    punctuation. A decimal point between two digits is kept (as the letter "d"): "1.5%" must not match "15%"."""
    for k, v in _LIG.items():
        s = s.replace(k, v)
    return re.sub(r"[^0-9a-z]", "", DECIMAL.sub("d", s.lower()))


def numbers(s: str) -> set:
    """The numbers written in a text, in compact form."""
    return {compact(m) for m in NUMTOK.findall(s)}


@dataclass
class Resolution:
    ok: bool
    status: str            # exact | approximate | not_found | no_such_file | too_short
    source: str = ""
    page: int = 0
    section: str = ""
    locator: str = ""
    matched_text: str = ""


# ------------------------------------------------------------ PDF index

class PdfIndex:
    def __init__(self, doc: PdfDoc):
        self.doc = doc
        self.pages: dict[int, str] = {}
        self.offsets: dict[int, list[tuple[int, int]]] = {}  # page -> [(compact_offset, line_idx)]
        self.nums: dict[int, set] = {}  # page -> the numbers printed on it
        for i, ln in enumerate(doc.lines):
            buf = self.pages.get(ln.page, "")
            self.offsets.setdefault(ln.page, []).append((len(buf), i))
            self.pages[ln.page] = buf + compact(ln.text)
            self.nums.setdefault(ln.page, set()).update(numbers(ln.text))

    def line_at(self, page: int, off: int) -> int:
        best = None
        for o, i in self.offsets.get(page, []):
            if o <= off:
                best = i
            else:
                break
        return best if best is not None else 0

    def find(self, quote: str, page_hint: int = 0) -> tuple[str, int, int, float]:
        """Return (status, page, first_line_idx, coverage). When the quote is printed on several pages (an abstract
        sentence repeated in the results), the page the model named wins if the quote is there; otherwise the first."""
        segments = [compact(s) for s in ELLIPSIS.split(quote) if compact(s)]
        if not segments:
            return "too_short", 0, 0, 0.0
        q = max(segments, key=len)
        order = sorted(self.pages.items(), key=lambda kv: kv[0] != page_hint)  # stable: the named page first
        if len(q) < 10:
            # very short quotes (a single number) are only accepted if they occur exactly once in the document
            hits = [(p, t.find(q)) for p, t in order if q in t]
            once = sum(t.count(q) for t in self.pages.values()) == 1
            if once or (hits and len(q) >= 6):
                p, off = hits[0]
                return "exact", p, self.line_at(p, off), 1.0
            return "too_short", 0, 0, 0.0
        for p, t in order:
            off = t.find(q)
            if off >= 0:
                if all(s in t for s in segments):
                    return "exact", p, self.line_at(p, off), 1.0
        # fuzzy: fraction of 12-char shingles present on the same page
        k = 12
        sh = [q[i:i + k] for i in range(0, max(1, len(q) - k + 1), 6)]
        best = (0.0, 0, 0)
        for p, t in self.pages.items():
            hits = [t.find(s) for s in sh]
            cov = sum(h >= 0 for h in hits) / len(sh)
            if cov > best[0]:
                first = min([h for h in hits if h >= 0], default=0)
                best = (cov, p, first)
        cov, p, off = best
        # a near match may differ in a word or two, never in a number: every number quoted must be printed on that page
        if cov >= 0.75 and numbers(quote) <= self.nums.get(p, set()):
            return "approximate", p, self.line_at(p, off), cov
        return "not_found", 0, 0, cov


# ------------------------------------------------------------ tables

def _load_sheets(path) -> dict:
    """Parsed tables of a data file, cached per process (see formats.load_tables)."""
    from .formats import load_tables
    return load_tables(path)


NUM_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?")


def _find_in_table(path: str, quote: str, sheet_hint: str = "") -> tuple[str, str, str]:
    """Return (status, locator, matched_text)."""
    sheets = _load_sheets(path)
    q = compact(quote)
    nums = NUM_RE.findall(quote)
    order = sorted(sheets.items(), key=lambda kv: (sheet_hint.lower() not in str(kv[0]).lower(),))
    for name, df in order:
        df = df.fillna("")
        vals = df.values
        # 1) a single cell that contains the quote
        if q:
            for r in range(vals.shape[0]):
                row = vals[r]
                for c in range(vals.shape[1]):
                    cell = compact(str(row[c]))
                    if cell and (q == cell or (len(q) >= 4 and q in cell)):
                        return "exact", f"sheet '{name}', cell {_excel_col(c)}{r + 1}", str(row[c])[:200]
        # 2) a row that contains all the quote's numbers and/or its text
        for r in range(vals.shape[0]):
            joined = " | ".join(str(x) for x in vals[r])
            jc = compact(joined)
            if q and len(q) >= 6 and q in jc:
                return "exact", f"sheet '{name}', row {r + 1}", joined[:300]
            if len(nums) >= 2:
                words = compact(NUM_RE.sub(" ", quote))
                if words and words not in jc:
                    continue
                row_nums = []
                for x in vals[r]:
                    row_nums += [float(v) for v in NUM_RE.findall(str(x)) if _isfloat(v)]
                if all(_num_match(n, row_nums) for n in nums):
                    return "approximate", f"sheet '{name}', row {r + 1}", joined[:300]
    return "not_found", "", ""


def _isfloat(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False


def _num_match(n: str, row_nums: list[float]) -> bool:
    """A quoted number matches a cell if the cell, rounded to the quote's precision, equals it."""
    if not _isfloat(n):
        return False
    d = len(n.split(".")[1]) if "." in n and "e" not in n.lower() else 0
    f = float(n)
    return any(abs(round(x, d) - f) < 1e-9 or abs(x - f) < 1e-12 for x in row_nums)


def _find_in_text(text: str, quote: str) -> tuple[str, int, int, str]:
    lines = text.splitlines()
    q = compact(quote)
    if not q:
        return "too_short", 0, 0, ""
    for i, l in enumerate(lines):
        if q in compact(l):
            return "exact", i + 1, i + 1, l.strip()[:200]
    # multi-line quotes
    comp, starts = "", []
    for i, l in enumerate(lines):
        starts.append(len(comp))
        comp += compact(l)
    off = comp.find(q)
    if off >= 0:
        a = max(i for i, s in enumerate(starts) if s <= off)
        b = max(i for i, s in enumerate(starts) if s <= off + len(q) - 1)
        return "exact", a + 1, b + 1, " ".join(x.strip() for x in lines[a:b + 1])[:300]
    return "not_found", 0, 0, ""


# ------------------------------------------------------------ public API

class CitationResolver:
    def __init__(self, bundle: PaperBundle, repro_dir: Path | None = None):
        self.b = bundle
        self.repro_dir = repro_dir
        self._pdf_idx: dict[str, PdfIndex] = {}

    def _pdf_index(self, doc: PdfDoc) -> PdfIndex:
        if doc.rel_path not in self._pdf_idx:
            self._pdf_idx[doc.rel_path] = PdfIndex(doc)
        return self._pdf_idx[doc.rel_path]

    def resolve(self, cit: dict) -> Resolution:
        src = (cit.get("source") or "").replace("\\", "/").strip().lstrip("./")
        quote = (cit.get("quote") or "").strip().strip('"“”')
        locator = (cit.get("locator") or "").strip()
        if src.startswith(self.b.paper_id + "/"):
            src = src[len(self.b.paper_id) + 1:]

        # ---- reproduction scripts / outputs written by the agent
        # (a file the paper itself supplies under outputs/ or repro/ is a data file like any other)
        if (src.startswith("repro/") or src.startswith("outputs/")) and self.b.data(src) is None:
            name = Path(src).name
            if not self.repro_dir:
                return Resolution(False, "no_such_file", src)
            cands = [self.repro_dir / name]
            if name.endswith(".py"):
                cands.append(self.repro_dir / name.replace(".py", ".out.txt"))
            elif name.endswith(".out.txt"):
                cands.insert(0, self.repro_dir / name.replace(".out.txt", ".py"))
            for f in cands:
                if f.is_file():
                    st, a, b, txt = _find_in_text(f.read_text(encoding="utf-8", errors="replace"), quote)
                    if st == "exact":
                        return Resolution(True, "exact", f"repro/{f.name}", 0, "", f"lines {a}-{b}" if b != a else f"line {a}", txt)
            return Resolution(False, "not_found" if any(f.is_file() for f in cands) else "no_such_file", src)

        # ---- no PDF: "the paper" is the text document that holds it (Word, HTML...; see ingest.MAIN_TEXT_EXT)
        if (src == "" or src.lower() in ("paper", "main paper")) and self.b.main_pdf is None \
                and getattr(self.b, "main_text", ""):
            src = self.b.main_text
        # ---- PDFs (paper or supplements)
        if src.lower().endswith(".pdf") or src == "" or src.lower() in ("paper", "main paper"):
            doc = self.b.pdf(src) if src.lower().endswith(".pdf") else self.b.main_pdf
            if doc is None:
                return Resolution(False, "no_such_file", src)
            idx = self._pdf_index(doc)
            hint = cit.get("page") if isinstance(cit.get("page"), int) else 0
            st, page, line_i, cov = idx.find(quote, hint)
            if st in ("exact", "approximate"):
                ln = doc.lines[line_i] if doc.lines else None
                loc = self._clean_locator(locator, doc)
                return Resolution(True, st, doc.rel_path, page, ln.section if ln else "", loc, ln.text if ln else "")
            # quote not found in the cited PDF: maybe the model cited the wrong PDF
            for other in self.b.all_pdfs():
                if other is doc:
                    continue
                st2, page2, li2, _ = self._pdf_index(other).find(quote)
                if st2 in ("exact", "approximate"):
                    ln = other.lines[li2]
                    return Resolution(True, st2, other.rel_path, page2, ln.section, self._clean_locator(locator, other), ln.text)
            return Resolution(False, st, doc.rel_path)

        # ---- data / code / text files
        df = self.b.data(src)
        if df is None:
            return Resolution(False, "no_such_file", src)
        path = str(self.b.root / df.rel_path)
        if df.kind in ("table", "rdata"):
            if not quote:
                return Resolution(True, "file_only", df.rel_path, 0, "", locator, "")
            m = re.search(r"sheet\s*['\"]?([^'\",]+)", locator, re.I)
            try:
                st, loc, txt = _find_in_table(path, quote, m.group(1).strip() if m else "")
            except Exception as e:  # unreadable table
                return Resolution(False, f"unreadable: {e}", df.rel_path)
            return Resolution(st != "not_found", st, df.rel_path, 0, "", loc, txt)
        text = df.searchable or Path(path).read_text(encoding="utf-8", errors="replace")
        st, a, b, txt = _find_in_text(text, quote)
        if st == "exact":
            return Resolution(True, st, df.rel_path, 0, "", f"lines {a}-{b}" if b != a else f"line {a}", txt)
        return Resolution(False, st, df.rel_path)

    @staticmethod
    def _clean_locator(locator: str, doc: PdfDoc) -> str:
        """Keep figure/table labels only if that label exists in the document."""
        if not locator:
            return ""
        labels_text = " ".join(c["label"] for c in doc.captions) + " " + " ".join(l.text for l in doc.lines)
        lt = compact(labels_text)
        def ok(m):
            kind = m.group(1).lower()
            num = m.group(2).lower()
            variants = [compact(kind + num), "fig" + num if kind.startswith("fig") else "", "figure" + num if kind.startswith("fig") else ""]
            return any(v and v in lt for v in variants)
        bad = [m.group(0) for m in LABEL_RE.finditer(locator) if not ok(m)]
        for b in bad:
            locator = locator.replace(b, f"{b} [label not found in source]")
        return locator


def verify_citations(obj, resolver: CitationResolver, audit: list, path: str = "") -> int:
    """Walk a dossier dict; replace each ``citations`` list with only verified, rewritten citations.

    Returns the number of verified citations kept. Every decision is appended to ``audit``.
    """
    kept = 0
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k == "citations" and isinstance(v, list):
                good = []
                for c in v:
                    r = resolver.resolve(c)
                    audit.append({"where": path, "claimed": c, "status": r.status, "ok": r.ok,
                                  "resolved": {"source": r.source, "page": r.page, "section": r.section, "locator": r.locator}})
                    if r.ok:
                        good.append({"paper_id": resolver.b.paper_id, "source": r.source, "page": r.page,
                                     "section": r.section, "locator": r.locator or c.get("locator", ""),
                                     "quote": (c.get("quote") or "").strip(), "match": r.status,
                                     "model_page": c.get("page", 0)})
                # de-duplicate
                seen, uniq = set(), []
                for g in good:
                    key = (g["source"], g["page"], compact(g["quote"])[:60], g["locator"])
                    if key not in seen:
                        seen.add(key)
                        uniq.append(g)
                obj[k] = uniq
                kept += len(uniq)
            else:
                kept += verify_citations(v, resolver, audit, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            kept += verify_citations(v, resolver, audit, f"{path}[{i}]")
    return kept
