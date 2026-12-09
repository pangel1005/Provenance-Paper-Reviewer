"""Turn a paper folder into an addressable evidence bundle.

Every piece of text the model sees is tagged with where it came from
(file, PDF page, detected section), so that every citation the model makes
can be checked mechanically afterwards (see ``locate.py``).
"""
from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

from .formats import ARCHIVE_EXT, DOC_EXT, RDATA_EXT, TABLE_EXT, docx_text, load_tables, zip_listing

PDF_EXT = {".pdf"}
CODE_EXT = {".py", ".r", ".rmd", ".ipynb", ".m", ".jl", ".sh", ".do", ".sas", ".stan", ".c", ".cpp", ".java", ".js", ".ts", ".sql"}
TEXT_EXT = {".md", ".txt", ".rd", ".json", ".yaml", ".yml", ".tex", ".bib", ".xml", ""}
HTML_EXT = {".html", ".htm", ".xhtml"}
# documents that can carry the paper's text when no PDF is supplied
MAIN_TEXT_EXT = DOC_EXT | HTML_EXT | {".md", ".txt", ".tex", ".rtf"}

KNOWN_HEADINGS = re.compile(
    r"^(abstract|summary|introduction|background|methods?|materials and methods|"
    r"methods and materials|study design|results?|discussion|conclusions?|"
    r"references( and notes)?|acknowledg(e)?ments?|supplementary (material|information)|"
    r"online methods|statistical analysis|data availability|code availability|"
    r"reporting summary|author contributions|competing interests|limitations|"
    r"extended data|correction|erratum|retraction)\b[\s.:]*$",
    re.I,
)
CAPTION_RE = re.compile(r"^\s*(Table|Fig\.?|Figure|Extended Data Fig\.?|Supplementary Table|Supplementary Fig\.?)\s*(S?\d+[A-Za-z]?)\b", re.I)
REFS_RE = re.compile(r"^(references|references and notes|literature cited|bibliography)$", re.I)
# words a heading never ends on: a line ending on one is a sentence that goes on in the next line
FUNCTION_WORDS = {"a", "an", "the", "of", "to", "in", "on", "at", "by", "for", "from", "with", "and", "or", "but",
                  "as", "is", "was", "were", "are", "be", "been", "that", "which", "than", "into", "onto", "between"}


@dataclass
class PdfLine:
    page: int          # 1-based PDF page
    text: str
    section: str


@dataclass
class PdfDoc:
    rel_path: str
    pages: list[str]                       # plain text per page
    lines: list[PdfLine] = field(default_factory=list)
    captions: list[dict] = field(default_factory=list)  # {label, page, text}


@dataclass
class DataFile:
    rel_path: str
    kind: str          # table | rdata | code | text | other
    sha256: str
    size: int
    profile: str       # human/LLM-readable description (head rows etc.)
    searchable: str = ""  # full text rendering used to validate data citations (may be capped)


@dataclass
class PaperBundle:
    paper_id: str
    root: Path
    main_pdf: PdfDoc | None
    other_pdfs: list[PdfDoc]
    data_files: list[DataFile]
    readme: str
    main_text: str = ""  # when no PDF could be read: the data file that holds the paper's text (rel path)
    unreadable: list = field(default_factory=list)  # PDFs that could not be opened: "rel path: error"

    def all_pdfs(self) -> list[PdfDoc]:
        return ([self.main_pdf] if self.main_pdf else []) + self.other_pdfs

    def pdf(self, rel_path: str) -> PdfDoc | None:
        rp = rel_path.replace("\\", "/").lstrip("./")
        for d in self.all_pdfs():
            if d.rel_path == rp or d.rel_path.endswith("/" + rp) or Path(d.rel_path).name == Path(rp).name:
                return d
        return None

    def data(self, rel_path: str) -> DataFile | None:
        rp = rel_path.replace("\\", "/").lstrip("./")
        for d in self.data_files:
            if d.rel_path == rp or d.rel_path.endswith("/" + rp):
                return d
        for d in self.data_files:  # fallback on bare filename
            if Path(d.rel_path).name == Path(rp).name:
                return d
        return None


# ---------------------------------------------------------------- utilities

_LIG = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl",
        "−": "-", "–": "-", "—": "-", "‐": "-", "‑": "-",
        " ": " ", " ": " ", " ": " ", "‘": "'", "’": "'",
        "“": '"', "”": '"', "·": ".", "•": " "}


def norm(s: str) -> str:
    """Normalisation used for quote matching: ligatures, dashes, de-hyphenation, whitespace, case."""
    for k, v in _LIG.items():
        s = s.replace(k, v)
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)   # hyphenated line breaks
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- PDFs

def _reattach_orphans(blocks: list) -> list:
    """Put stray one/two-line text blocks back into the paragraph they sit in geometrically.

    Text edited into a PDF after typesetting (corrections, stamps - and planted errors) is often stored at the
    end of the content stream, so plain extraction moves it out of its sentence. We find blocks of <=2 lines
    whose box lies inside another block's box, merge their lines into that block and rebuild the reading order
    of that block by baseline (y) then x.
    """
    def bbox(bl):
        xs0, ys0, xs1, ys1 = zip(*(l[0] for l in bl))
        return min(xs0), min(ys0), max(xs1), max(ys1)

    boxes = [bbox(b) for b in blocks]
    host_of = {}
    for i, bl in enumerate(blocks):
        if len(bl) > 2:
            continue
        x0, y0, x1, y1 = boxes[i]
        cy = (y0 + y1) / 2
        best = None
        for j, other in enumerate(blocks):
            if j == i or len(other) <= len(bl):
                continue
            X0, Y0, X1, Y1 = boxes[j]
            overlap = min(x1, X1) - max(x0, X0)
            # an edited first/last line of a paragraph sits just outside the remaining lines' box: allow ~one line
            lh = sorted(l[0][3] - l[0][1] for l in other)[len(other) // 2]
            if Y0 - 0.8 * lh <= cy <= Y1 + 0.8 * lh and overlap > 0.5 * (x1 - x0):
                best = j if best is None or (X1 - X0) * (Y1 - Y0) < (boxes[best][2] - boxes[best][0]) * (boxes[best][3] - boxes[best][1]) else best
        if best is not None:
            host_of[i] = best
    if not host_of:
        return blocks
    merged = {j: list(blocks[j]) for j in set(host_of.values())}
    for i, j in host_of.items():
        merged[j].extend(blocks[i])
    out = []
    for k, bl in enumerate(blocks):
        if k in host_of:
            continue
        if k in merged:
            lines = sorted(merged[k], key=lambda l: ((l[0][1] + l[0][3]) / 2, l[0][0]))
            rows: list = []
            for l in lines:
                cy = (l[0][1] + l[0][3]) / 2
                if rows and abs(rows[-1]["cy"] - cy) <= 0.45 * (l[0][3] - l[0][1]):
                    rows[-1]["parts"].append(l)
                else:
                    rows.append({"cy": cy, "parts": [l]})
            bl = []
            for r in rows:
                parts = sorted(r["parts"], key=lambda l: l[0][0])
                text = " ".join(p[1] for p in parts)
                bb = (min(p[0][0] for p in parts), min(p[0][1] for p in parts), max(p[0][2] for p in parts), max(p[0][3] for p in parts))
                bl.append((bb, text, max(p[2] for p in parts), all(p[3] for p in parts)))
        out.append(bl)
    return out


def read_pdf(path: Path, rel: str) -> PdfDoc:
    doc = pymupdf.open(path)
    pages, lines, captions = [], [], []
    # body font size = most common size weighted by characters
    size_hist: dict[float, int] = {}
    raw = []
    for pno, page in enumerate(doc, start=1):
        # one text page for both extractions, so block and line numbers agree
        tp = page.get_textpage(flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)
        d = page.get_text("dict", textpage=tp)
        # In justified PDFs every word is its own span with no space character between them: joining the spans glues
        # the words together. PyMuPDF's word list splits on the gaps too, so the line is rebuilt from it; the
        # joined spans are kept only when the two disagree on anything but spaces.
        by_line: dict[tuple[int, int], list[str]] = {}
        for w in page.get_text("words", textpage=tp):
            by_line.setdefault((w[5], w[6]), []).append(w[4])
        blocks = []
        for bi, b in enumerate(d.get("blocks", [])):
            bl = []
            for li, l in enumerate(b.get("lines", [])):
                spans = [s for s in l.get("spans", []) if s.get("text", "").strip()]
                if not spans:
                    continue
                text = "".join(s["text"] for s in spans).strip()
                spaced = " ".join(by_line.get((b.get("number", bi), li), []))
                if spaced and "".join(spaced.split()) == "".join(text.split()) and len(spaced.split()) > len(text.split()):
                    text = spaced
                size = max(s["size"] for s in spans)
                bold = all((s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower() for s in spans)
                for s in spans:
                    k = round(s["size"], 1)
                    size_hist[k] = size_hist.get(k, 0) + len(s["text"])
                bl.append((tuple(l["bbox"]), text, size, bold))
            if bl:
                blocks.append(bl)
        blocks = _reattach_orphans(blocks)
        page_lines = [(t, s, b, bb[2] - bb[0]) for bl in blocks for (bb, t, s, b) in bl]
        raw.append(page_lines)
        pages.append("\n".join(l[0] for l in page_lines))
    body = max(size_hist, key=size_hist.get) if size_hist else 10.0

    section = "Front matter"
    in_back = False  # after the reference list: figures and tables printed at the end (Science) are sections of their own
    in_caption = False  # inside such a figure or table, a larger line is a row or panel label, not a heading
    # a journal's running head ("RESEARCH", "Article") is printed on every page: it is not a section of the paper
    seen_on: dict[str, set] = {}
    for pno, page_lines in enumerate(raw, start=1):
        for l in page_lines:
            seen_on.setdefault(l[0], set()).add(pno)
    running = {t for t, ps in seen_on.items() if len(ps) >= 3}
    for pno, page_lines in enumerate(raw, start=1):
        # A heading is a line of its own. A line as wide as the page's text lines whose next line carries the sentence
        # on is running text, whatever its font (a scanned paper gives every line a slightly different size); so are
        # the panel letters of a figure.
        full = sorted(w for t, _, _, w in page_lines if len(t.split()) >= 6)
        colw = full[len(full) // 2] if len(full) >= 8 else 0
        for i, (text, size, bold, width) in enumerate(page_lines):
            runs_on = bool(colw and width > 0.8 * colw and page_lines[i + 1][0][:1].islower()) if i + 1 < len(page_lines) else False
            is_known = bool(KNOWN_HEADINGS.match(text))
            words = text.split()
            looks_heading = (len(text) <= 60 and text[:1].isupper() and not text.endswith(("-", ",", ";"))
                             and not re.search(r"[,()\d=±%]", text) and not CAPTION_RE.match(text)
                             and all(len(w) <= 20 for w in words) and size >= body - 0.5
                             and any(len(re.sub(r"[^A-Za-z]", "", w)) >= 4 for w in words)
                             and not re.search(r"[.?!] \S", text) and not runs_on and text not in running)
            # a heading does not end on a function word ("... similar in appearance to"), and it does not start in the
            # middle of a sentence: the line before it ends one, or is short (a paragraph's last line, another heading).
            # Scanned papers print some body lines larger than the rest, which otherwise pass for headings.
            k = i - 1  # the line before, skipping a running head printed between two halves of a sentence
            while k >= 0 and (page_lines[k][0] in running or re.search(r"\((19|20)\d{2}\)", page_lines[k][0])):
                k -= 1
            prev = page_lines[k][0] if k >= 0 else ""
            pw = prev.split()
            open_end = len(pw) >= 6 and not re.search(r"[.:?!)\]]$", prev)
            mid_sentence = len(pw) >= 6 and (prev.endswith(("-", ",")) or pw[-1].lower() in FUNCTION_WORDS
                                             or CAPTION_RE.match(prev) is not None or (open_end and text.endswith(".")))
            dangling = bool(words) and words[-1].lower().strip(".,;:") in FUNCTION_WORDS
            is_styled = looks_heading and not dangling and not mid_sentence and (
                (size >= body + 1.5 and len(words) <= 10) or (bold and 1 <= len(words) <= 5 and len(text) <= 45))
            if is_known or (is_styled and not in_caption):
                # an apostrophe the PDF font does not map comes out as U+FFFD ("Alzheimer�s disease")
                section = re.sub(r"(?<=[A-Za-z])�(?=s)", "’", re.sub(r"[\s.:]+$", "", text))[:80]
                in_back, in_caption = bool(REFS_RE.match(section)), False
            m = CAPTION_RE.match(text)
            if m and len(text) > 6:
                kw = m.group(1).rstrip(".")
                kw = {"fig": "Fig.", "figure": "Figure"}.get(kw.lower(), kw)
                if kw.lower().endswith(" fig"):
                    kw += "."
                captions.append({"label": f"{kw} {m.group(2)}", "page": pno, "text": text[:160]})
                if in_back:
                    section, in_caption = f"{kw} {m.group(2)}", True
            lines.append(PdfLine(pno, text, section))
    return PdfDoc(rel, pages, lines, captions)


def pdf_for_prompt(d: PdfDoc, max_chars: int = 400_000) -> str:
    """Page-tagged, section-tagged rendering of a PDF for the model."""
    out, cur_sec, total = [], None, 0
    for pno in range(1, len(d.pages) + 1):
        out.append(f"\n<<< {d.rel_path} | PDF page {pno} >>>")
        for ln in (l for l in d.lines if l.page == pno):
            if ln.section != cur_sec:
                cur_sec = ln.section
                out.append(f"[section: {cur_sec}]")
            out.append(ln.text)
            total += len(ln.text) + 1
            if total > max_chars:
                out.append(f"[... truncated at {max_chars} characters; the rest of {d.rel_path} is available to the analysis sandbox ...]")
                return "\n".join(out)
    return "\n".join(out)


# ---------------------------------------------------------------- data files

def _df_to_text(df, max_rows: int, max_cols: int = 40, max_cell: int = 60) -> str:
    sub = df.iloc[:max_rows, :max_cols].copy()
    sub = sub.map(lambda v: (str(v)[:max_cell] if v == v else "") if v is not None else "")  # NaN -> ""
    buf = io.StringIO()
    sub.to_csv(buf, index=False, header=False)
    return buf.getvalue()


def _excel_col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def profile_table(path: Path, rel: str, head_rows: int, search_cap: int) -> tuple[str, str]:
    parts, search = [], []
    sheets = load_tables(path)
    for name, df in sheets.items():
        df = df.fillna("")
        parts.append(f"--- sheet '{name}': {df.shape[0]} rows x {df.shape[1]} cols "
                     f"(spreadsheet row r = pandas header=None index r-1; columns A..{_excel_col(max(df.shape[1]-1,0))})")
        parts.append(_df_to_text(df, head_rows))
        if df.shape[0] > head_rows:
            parts.append(f"... ({df.shape[0] - head_rows} more rows)")
    return "\n".join(parts), "\n".join(search)[:search_cap]


def profile_rdata(path: Path) -> tuple[str, str]:
    try:
        import pyreadr
        res = pyreadr.read_r(str(path))
    except Exception as e:  # pragma: no cover
        return f"(could not be parsed in Python: {e})", ""
    parts, search = [], []
    for k, df in res.items():
        parts.append(f"--- R object '{k}': {df.shape[0]} rows x {df.shape[1]} cols; columns: {list(df.columns)}")
        parts.append(df.head(8).to_csv(index=False))
        search.append(df.head(5000).to_csv(index=False))
    parts.append("Load in the sandbox with: import pyreadr; objs = pyreadr.read_r(path)")
    return "\n".join(parts), "\n".join(search)[:3_000_000]


def html_text(raw: str) -> str:
    """Visible text of an HTML page, one block per line."""
    import html as _html
    raw = re.sub(r"(?is)<(script|style|head)\b.*?</\1\s*>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|table|section|article|caption|figcaption)\s*>", "\n", raw)
    raw = re.sub(r"(?i)</t[dh]\s*>", " | ", raw)
    txt = _html.unescape(re.sub(r"<[^>]+>", " ", raw))
    lines = (re.sub(r"[ \t\u00a0]+", " ", l).strip(" |") for l in txt.splitlines())
    return "\n".join(l for l in lines if l)


def numbered(text: str, max_lines: int = 1500) -> str:
    ls = text.splitlines()
    body = "\n".join(f"{i:>4}| {l}" for i, l in enumerate(ls[:max_lines], start=1))
    if len(ls) > max_lines:
        body += f"\n... ({len(ls) - max_lines} more lines)"
    return body


_BUNDLES: dict = {}


def load_paper(folder: Path, head_rows: int = 12, search_cap: int = 6_000_000) -> PaperBundle:
    """Read a paper folder once per process; the review, the collection summary and the viewer share the bundle
    (it is never modified after loading)."""
    key = (str(Path(folder).resolve()), head_rows, search_cap)
    if key not in _BUNDLES:
        _BUNDLES[key] = _load_paper(Path(folder), head_rows, search_cap)
    return _BUNDLES[key]


def _load_paper(folder: Path, head_rows: int = 12, search_cap: int = 6_000_000) -> PaperBundle:
    folder = folder.resolve()
    rel = lambda p: p.relative_to(folder).as_posix()
    # version-control, system and dependency folders inside a paper are not part of the paper
    skip = lambda p: any(part.startswith((".", "__MACOSX", "__pycache__")) or part in ("node_modules", "venv", "site-packages")
                         for part in p.relative_to(folder).parts[:-1]) or p.name in (".DS_Store", "Thumbs.db")
    files = sorted(p for p in folder.rglob("*") if p.is_file() and not skip(p))
    pdfs = [p for p in files if p.suffix.lower() in PDF_EXT]
    # main paper: paper.pdf, else the largest top-level PDF, else the largest PDF; a PDF that cannot be opened is
    # skipped (and reported) instead of failing the whole paper
    order = sorted(pdfs, key=lambda p: (p.name.lower() != "paper.pdf", p.parent != folder, -p.stat().st_size))
    read, unreadable = {}, []
    for p in order:
        try:
            read[p] = read_pdf(p, rel(p))
        except Exception as e:
            msg = str(e).replace(str(p), rel(p)).replace(str(p).replace("\\", "\\\\"), rel(p))  # no local paths
            unreadable.append(f"{rel(p)}: {type(e).__name__}: {msg[:160]}")
    main = next((p for p in order if p in read), None)
    main_doc = read[main] if main else None
    others = [read[p] for p in pdfs if p in read and p != main]

    data_files = []
    for p in files:
        if p.suffix.lower() in PDF_EXT or p.name.lower() == "readme.md" and p.parent == folder:
            continue
        ext = p.suffix.lower()
        try:
            if ext in TABLE_EXT:
                prof, search = profile_table(p, rel(p), head_rows, search_cap)
                kind = "table"
            elif ext in RDATA_EXT:
                prof, search = profile_rdata(p)
                kind = "rdata"
            elif ext in CODE_EXT:
                txt = p.read_text(encoding="utf-8", errors="replace")
                if ext == ".ipynb":
                    import json
                    nb = json.loads(txt)
                    txt = "\n".join("".join(c.get("source", [])) for c in nb.get("cells", []) if c.get("cell_type") == "code")
                prof, search, kind = numbered(txt), txt, "code"
            elif ext in DOC_EXT:
                txt = docx_text(p)
                prof, search, kind = numbered(txt, 600), txt, "text"
            elif ext in HTML_EXT and p.stat().st_size < 20_000_000:
                txt = html_text(p.read_text(encoding="utf-8", errors="replace"))
                prof, search, kind = numbered(txt, 600), txt, "text"
            elif ext in ARCHIVE_EXT:
                prof, search, kind = zip_listing(p), "", "other"
            elif ext in TEXT_EXT and p.stat().st_size < 2_000_000:
                txt = p.read_text(encoding="utf-8", errors="replace")
                prof, search, kind = numbered(txt, 400), txt, "text"
            else:
                prof, search, kind = "(binary file; not parsed)", "", "other"
        except Exception as e:
            prof, search, kind = f"(failed to parse: {type(e).__name__}: {e})", "", "other"
        data_files.append(DataFile(rel(p), kind, sha256(p), p.stat().st_size, prof, search))
    for u in unreadable:
        p = folder / u.split(": ", 1)[0]
        data_files.append(DataFile(rel(p), "other", sha256(p), p.stat().st_size,
                                   f"(PDF could not be opened: {u.split(': ', 1)[1]})", ""))

    main_text = ""
    if main_doc is None:  # no readable PDF: the largest text document (Word, HTML, Markdown...) is the paper
        cands = [x for x in data_files if x.kind == "text" and Path(x.rel_path).suffix.lower() in MAIN_TEXT_EXT
                 and x.rel_path.lower() not in ("readme.md", "readme.txt") and len(x.searchable) > 500]
        if cands:
            m = max(cands, key=lambda x: len(x.searchable))
            m.profile = numbered(m.searchable, 6000)
            data_files.remove(m)
            data_files.insert(0, m)
            main_text = m.rel_path

    readme = ""
    for name in ("README.md", "readme.md", "README.txt"):
        if (folder / name).exists():
            readme = (folder / name).read_text(encoding="utf-8", errors="replace")
            break
    return PaperBundle(folder.name, folder, main_doc, others, data_files, readme, main_text, unreadable)


SUPPLEMENT_DIR = re.compile(r"^(suppl|supp_|si$|s\d|data|code|scripts?|figures?|figs?|tables?|appendi|extended|source|"
                            r"additional|online|materials?|repro|outputs?|results?|notebooks?|analysis|src|docs?)", re.I)


def is_collection_with_loose_pdf(entries: list, subdirs: list) -> bool:
    """A folder with a PDF at its top level is one paper, unless it clearly holds several: at least two sub-folders
    that each have a PDF of their own at their top level and are not named like a paper's supplements or data, and
    no top-level file called paper.pdf. Without this rule one stray PDF beside the paper folders (the organisers'
    instructions) would turn the whole collection into a single paper."""
    if any(p.is_file() and p.name.lower() == "paper.pdf" for p in entries):
        return False
    own = [d for d in subdirs if not SUPPLEMENT_DIR.match(d.name)
           and any(f.is_file() and f.suffix.lower() == ".pdf" for f in d.iterdir())]
    return len(own) >= 2


def discover_papers(collection: Path) -> list[Path]:
    """A paper = a sub-folder of the collection (hidden and system folders such as .git or __MACOSX excluded),
    whatever files it holds: one without a PDF still gets a dossier. A folder with a PDF at its top level, or with
    files but no sub-folders, is itself one paper."""
    collection = collection.resolve()
    entries = list(collection.iterdir())
    subdirs = sorted(p for p in entries if p.is_dir() and not p.name.startswith((".", "__")))
    if any(p.is_file() and p.suffix.lower() == ".pdf" for p in entries):
        if is_collection_with_loose_pdf(entries, subdirs):
            return subdirs  # a collection with a PDF of its own at the top (instructions, a call for papers)
        return [collection]  # a single paper folder was given (its PDF is at the top level)
    if not subdirs and any(p.is_file() and not p.name.startswith(".") for p in entries):
        return [collection]  # a single paper folder without a PDF
    return subdirs


def bundle_for_prompt(b: PaperBundle, max_profile_chars: int = 60_000) -> str:
    parts = [f"PAPER_ID: {b.paper_id}"]
    if b.readme:
        parts.append("=== Folder README (provided by the organisers; describes files, not findings) ===\n" + b.readme.strip())
    if not b.main_pdf:
        parts.append("=== NO READABLE PDF WAS SUPPLIED FOR THIS PAPER ===\n" + (
            f"The paper's text is the file {b.main_text} (first file below, numbered lines). Cite it with source "
            f"'{b.main_text}' and a verbatim quote." if b.main_text else
            "No document with the paper's text was found; review only what the files below show, and give "
            "'Cannot be assessed' where the paper's text would be needed."))
        max_profile_chars = 200_000 if b.main_text else max_profile_chars
    if b.unreadable:
        parts.append("PDFs that could not be opened: " + "; ".join(b.unreadable))
    if b.main_pdf:
        parts.append("=== MAIN PAPER (" + b.main_pdf.rel_path + ") ===" + pdf_for_prompt(b.main_pdf))
        if b.main_pdf.captions:
            caps = "; ".join(sorted({f"{c['label']} (p.{c['page']})" for c in b.main_pdf.captions}))
            parts.append("Detected figure/table captions: " + caps)
    supp_left = 480_000  # all supplementary PDFs together; each is cut at 120k, the rest stays readable in the sandbox
    for d in b.other_pdfs:
        if supp_left < 2_000:
            parts.append(f"=== SUPPLEMENTARY PDF ({d.rel_path}) === [not shown: the supplements above fill the space; "
                         f"{len(d.pages)} pages, readable in the analysis sandbox]")
            continue
        text = pdf_for_prompt(d, min(120_000, supp_left))
        supp_left -= len(text)
        parts.append(f"=== SUPPLEMENTARY PDF ({d.rel_path}) ===" + text)
    if b.data_files:
        parts.append("=== DATA / CODE FILES (profiles only; full files are available in the sandbox) ===")
        used = 0
        for f in b.data_files:
            prof = f.profile
            if used > max_profile_chars * 2:  # a folder with hundreds of files: the rest are listed by name only
                parts.append(f"--- FILE {f.rel_path} [{f.kind}, {f.size} bytes] (profile not shown; open it in the sandbox)")
                continue
            if used + len(prof) > max_profile_chars:
                prof = prof[: max(2000, max_profile_chars - used)] + "\n...(profile truncated)"
            used += len(prof)
            parts.append(f"--- FILE {f.rel_path} [{f.kind}, {f.size} bytes, sha256 {f.sha256[:12]}]\n{prof}")
    else:
        parts.append("=== NO DATA OR CODE FILES WERE SUPPLIED FOR THIS PAPER ===")
    return "\n\n".join(parts)
