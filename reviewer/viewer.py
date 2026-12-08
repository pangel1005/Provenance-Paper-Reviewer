"""Offline HTML viewer for a finished run: outputs/index.html (+ outputs/viewer_assets/).

Every citation in the dossiers and the collection summary becomes clickable and opens the evidence itself:
the rendered PDF page with the quoted passage highlighted, the table rows around the cited cell, or the
reproduction script/output with the cited line marked. Built only from the run's outputs and the collection
folder; no network, no model calls.

    python -m reviewer.viewer --out outputs/run --collection path/to/collection
"""
from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path

import pymupdf

from .locate import _load_sheets
from .locate import compact

ZOOM = 1.6


def _walk_citations(obj, found: list):
    if isinstance(obj, dict):
        if "source" in obj and "quote" in obj and "paper_id" in obj:
            found.append(obj)
        for v in obj.values():
            _walk_citations(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _walk_citations(v, found)


def cite_key(c: dict) -> str:
    return f"{c.get('paper_id', '')}|{c.get('source', '')}|{c.get('page', 0)}|{c.get('quote', '')}"


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


_TEXTPAGES: dict = {}


def _quote_rects(page, quote: str) -> list:
    """Rectangles of the quoted passage on a PDF page (searched in 4-word chunks, tolerant of line breaks)."""
    words = [w for w in re.split(r"\s+", quote.replace("...", " ").strip()) if w]
    rects, seen = [], set()
    if not words:
        return rects
    tp = _TEXTPAGES.get(id(page))
    if tp is None:  # building a page's text layer is the slow part of search_for: do it once per page
        tp = _TEXTPAGES[id(page)] = page.get_textpage()
    chunks = [" ".join(words[i:i + 4]) for i in range(0, len(words), 4)] if len(words) > 4 else [" ".join(words)]
    for ch in chunks:
        if len(ch) < 4:
            continue
        for r in page.search_for(ch, quads=False, textpage=tp):
            k = (round(r.x0), round(r.y0))
            if k not in seen:
                seen.add(k)
                rects.append(r)
    if not rects:  # fall back to single distinctive words (e.g. numbers)
        for w in words:
            if len(w) >= 5 or re.search(r"\d", w):
                rects += page.search_for(w, quads=False, textpage=tp)[:2]
    W, H = page.rect.width, page.rect.height
    return [[round(r.x0 / W, 4), round(r.y0 / H, 4), round(r.width / W, 4), round(r.height / H, 4)] for r in rects[:60]]


def _line_hits(lines: list[str], quote: str) -> list[int]:
    q = compact(quote)
    if not q:
        return []
    hits = [i for i, ln in enumerate(lines, 1) if q in compact(ln)]
    if hits:
        return hits[:5]
    # quote spans several lines
    for i in range(len(lines)):
        acc = ""
        for j in range(i, min(i + 8, len(lines))):
            acc += compact(lines[j])
            if q in acc:
                return list(range(i + 1, j + 2))
    return [i for i, ln in enumerate(lines, 1) if len(compact(ln)) > 8 and compact(ln) in q][:5]


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _table_window(path: Path, locator: str, quote: str) -> dict:
    sheets = _load_sheets(path)  # cached: big workbooks are cited many times
    m = re.search(r"sheet '([^']+)'", locator or "")
    name = m.group(1) if m and m.group(1) in sheets else next(iter(sheets))
    df = sheets[name].fillna("")
    row = col = None
    mc = re.search(r"cell ([A-Z]+)(\d+)", locator or "")
    mr = re.search(r"row (\d+)", locator or "")
    if mc:
        col, row = _col_index(mc.group(1)), int(mc.group(2))
    elif mr:
        row = int(mr.group(1))
    if row is None:
        return {"sheet": name, "rows": [], "note": "location inside the file not resolved"}
    lo, hi = max(1, row - 4), min(df.shape[0], row + 4)
    ncol = min(df.shape[1], 14)
    c0 = 0 if col is None or col < ncol else max(0, col - 6)
    cols = list(range(c0, min(df.shape[1], c0 + ncol)))
    header = [_letters(c) for c in cols]
    rows = [[r] + [str(df.iat[r - 1, c])[:40] for c in cols] for r in range(lo, hi + 1)]
    return {"sheet": name, "header": header, "rows": rows, "row": row,
            "col": (cols.index(col) if col is not None and col in cols else None), "nrows": int(df.shape[0])}


def _letters(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def build_viewer(out_root: Path, collection_dir: Path, log=print) -> Path:
    _TEXTPAGES.clear()  # keyed by id(page): valid only while this build holds its pages open
    out_root, collection_dir = Path(out_root), Path(collection_dir)
    assets = out_root / "viewer_assets"
    assets.mkdir(exist_ok=True)
    dossiers = []
    for p in sorted(out_root.iterdir()):
        f = p / "dossier.json"
        if p.is_dir() and f.is_file():
            dossiers.append(json.loads(f.read_text(encoding="utf-8")))
    coll = {}
    cf = out_root / "collection_summary.json"
    if cf.is_file():
        coll = json.loads(cf.read_text(encoding="utf-8"))
    run_report = {}
    rf = out_root / "run_report.json"
    if rf.is_file():
        run_report = json.loads(rf.read_text(encoding="utf-8"))

    cites: list = []
    _walk_citations(dossiers, cites)
    _walk_citations(coll.get("summary", {}), cites)
    evidence, files, pages = {}, {}, {}
    pdf_cache: dict = {}
    for c in cites:
        k = cite_key(c)
        if k in evidence:
            continue
        pid, src, quote = c.get("paper_id", ""), c.get("source", ""), c.get("quote", "") or ""
        try:
            if src.startswith("repro/"):
                path = out_root / pid / src
                fk = f"{pid}|{src}"
                if fk not in files and path.is_file():
                    files[fk] = path.read_text(encoding="utf-8", errors="replace")[:60_000]
                lines = files.get(fk, "").splitlines()
                evidence[k] = {"kind": "text", "file": fk, "lines": _line_hits(lines, quote)}
            elif src.lower().endswith(".pdf"):
                path = collection_dir / pid / src
                pno = int(c.get("page") or 1)
                pk = f"{pid}|{src}|{pno}"
                if pk not in pages:
                    if path not in pdf_cache:
                        pdf_cache[path] = pymupdf.open(path)
                    doc = pdf_cache[path]
                    img = assets / f"{_safe(pid)}__{_safe(src)}__p{pno}.jpg"
                    if not img.exists():
                        doc[pno - 1].get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM)).save(str(img), jpg_quality=72)
                    pages[pk] = {"img": f"viewer_assets/{img.name}", "w": doc[pno - 1].rect.width,
                                 "h": doc[pno - 1].rect.height, "n": doc.page_count}
                rects = _quote_rects(pdf_cache[path][pno - 1], quote) if path in pdf_cache else []
                evidence[k] = {"kind": "pdf", "page": pk, "rects": rects}
            else:
                path = collection_dir / pid / src
                ext = path.suffix.lower()
                if ext in (".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".ods", ".dta", ".sav", ".parquet", ".feather",
                           ".rda", ".rdata", ".rds"):
                    evidence[k] = {"kind": "table", **_table_window(path, c.get("locator", ""), quote)}
                elif path.is_file():
                    if ext == ".docx":
                        from .formats import docx_text
                        txt = docx_text(path)
                    else:
                        txt = path.read_text(encoding="utf-8", errors="replace")
                    lines = txt.splitlines()
                    hits = _line_hits(lines, quote)
                    a = max(0, (hits[0] if hits else 1) - 15)
                    fk = f"{pid}|{src}|{a}"
                    files[fk] = "\n".join(lines[a:a + 40])
                    evidence[k] = {"kind": "text", "file": fk, "offset": a, "lines": [h - a for h in hits]}
                else:
                    evidence[k] = {"kind": "missing"}
        except Exception as e:  # never let the viewer break a run
            evidence[k] = {"kind": "missing", "error": f"{type(e).__name__}: {e}"}
    for d in pdf_cache.values():
        d.close()

    data = {"dossiers": dossiers, "collection": coll, "run": run_report, "evidence": evidence, "files": files,
            "pages": pages, "collection_name": collection_dir.name}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.replace("__DATA__", payload).replace("__TITLE__", html.escape(f"Review dossiers — {collection_dir.name}"))
    out = out_root / "index.html"
    out.write_text(page, encoding="utf-8")
    log(f"Viewer: {out} ({len(evidence)} citations linked, {len(pages)} PDF pages rendered)")
    return out


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
/* VOICE work: the audit a referee hands to an editor, every statement traceable
   IDEA an evidence ledger drawn as a skyline: each claim and each page of a paper is a block, its height the verified quotes behind it
   PICTURE isometric claim landscape (collection) and evidence skyline (paper), each with a flat grid; a honeycomb of every quote
   COLOUR milk ground, near-black ink, cobalt for verified evidence, vermilion for contradicted or flagged, warm greys for unknown
   TYPE system display sans 600 for titles, system sans for text, a built-in 5x7 dot matrix for the key figures
   LAYOUT laptop: paper list left, finding and figures across the top, the chart full width with its notes beside it; phone: stacked */
:root{
  --bg:#f4f1ea; --surf:#fffdf9; --surf2:#faf7f1; --line:#e6e0d4; --line2:#d5ccbc; --ink:#151515; --ink2:#38352f; --muted:#69645a;
  --blue:#2a55e5; --blue-bg:#ebf0ff; --blue-line:#c2d0fb; --red:#f0471a; --red-bg:#fff0e9; --red-line:#ffc4b0;
  --grey:#c8c0b1; --grey-bg:#efebe3;
  --sans:"Segoe UI Variable Text","SF Pro Text",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --display:"Segoe UI Variable Display","SF Pro Display",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:ui-monospace,"Cascadia Mono","SFMono-Regular",Consolas,monospace;
  color-scheme:light;
}
*{box-sizing:border-box;min-width:0}
html,body{margin:0;height:100%}
body{font:15px/1.55 var(--sans);color:var(--ink);background:var(--bg);overflow:hidden;-webkit-font-smoothing:antialiased}
a{color:var(--blue);text-decoration:none} a:hover{text-decoration:underline}
button{font:inherit;color:inherit}
code{font:13px var(--mono);background:var(--surf2);border:1px solid var(--line);border-radius:5px;padding:0 5px;overflow-wrap:anywhere}
::selection{background:#ffd9c9}

/* top bar */
header{height:60px;display:flex;align-items:center;gap:16px;padding:0 20px;background:var(--surf);border-bottom:1px solid var(--line)}
.mark{display:grid;grid-template-columns:repeat(3,6px);gap:2px;flex:none}
.mark i{width:6px;height:6px;border-radius:1.5px;background:var(--ink)}
.mark i.o{background:var(--red)} .mark i.e{background:transparent}
#wordmark{line-height:0;color:var(--ink);flex:0 1 auto;min-width:0}
svg.dots{max-width:100%;height:auto}
header .coll{color:var(--muted);font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-left:1px solid var(--line);padding-left:14px}
header .hint{margin-left:auto;color:var(--muted);font-size:13.5px;white-space:nowrap}

/* layout: the evidence column exists only while a source is open */
.app{display:grid;grid-template-columns:252px minmax(0,1fr) 0;height:calc(100% - 60px);transition:grid-template-columns .25s ease}
.app.ev{grid-template-columns:252px minmax(0,1fr) minmax(380px,42%)}
nav{overflow:auto;padding:16px 12px 30px;border-right:1px solid var(--line);background:var(--surf2)}
nav .sep{font-size:13px;font-weight:600;color:var(--muted);padding:18px 10px 6px}
nav button{display:block;width:100%;text-align:left;border:1px solid transparent;background:none;padding:10px 11px;border-radius:12px;cursor:pointer;margin:2px 0}
nav button:hover{background:var(--surf)}
nav button.active{background:var(--surf);border-color:var(--line);box-shadow:0 1px 2px rgba(60,45,20,.06)}
nav .pn{font-weight:600;font-size:14.5px;color:var(--ink)}
nav .ps{font-size:13px;color:var(--muted);margin-top:5px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
main{overflow:auto;container-type:inline-size}
.wrap{max-width:1240px;margin:0 auto;padding:30px clamp(16px,3.2vw,40px) 80px}
aside{border-left:1px solid var(--line);background:var(--surf);overflow:auto;display:flex;flex-direction:column}
.app:not(.ev) aside{visibility:hidden}

/* type */
h1{font:600 clamp(30px,3.6vw,44px)/1.07 var(--display);letter-spacing:-.022em;margin:0;color:var(--ink)}
h1 .soft{color:#a39c90;display:block}
.lede{font-size:17px;color:var(--ink2);margin:12px 0 0;max-width:62ch}
h2{font:600 23px/1.2 var(--display);letter-spacing:-.012em;margin:44px 0 6px}
h2 + .sub{color:var(--muted);margin:0 0 14px;font-size:14.5px;max-width:80ch}
h3{font-size:15.5px;font-weight:650;margin:20px 0 8px;display:flex;align-items:center;gap:8px}
p{color:var(--ink2)}
.muted{color:var(--muted)} .small{font-size:13.5px}

/* first screen */
.top{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:28px;align-items:end}
.figs{display:grid;grid-template-columns:repeat(2,auto);gap:16px 28px;justify-content:end}
.fig1 .v{line-height:0;color:var(--ink)} .fig1 .v.b{color:var(--blue)} .fig1 .v.r{color:var(--red)}
.fig1 .l{font-size:13.5px;color:var(--muted);margin-top:8px}
@container (max-width:860px){.top{grid-template-columns:1fr}.figs{justify-content:start;grid-template-columns:repeat(auto-fit,minmax(120px,max-content))}}

/* panels and charts */
.panel{background:var(--surf);border:1px solid var(--line);border-radius:18px;padding:22px 24px;margin:22px 0;box-shadow:0 1px 2px rgba(60,45,20,.04)}
.panel .ph{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
.panel .ph h2{margin:0}
.panel .ph .sub{color:var(--muted);font-size:14px}
.chartrow{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:26px;align-items:start;margin-top:10px}
@container (max-width:900px){.chartrow{grid-template-columns:1fr}}
.chart{min-height:200px}
svg.iso{display:block;overflow:visible}
svg.iso text{font:13px var(--sans);fill:var(--ink2);paint-order:stroke;stroke:var(--surf);stroke-width:4px}
svg.iso text.cl{fill:var(--muted);font-size:12.5px}
svg.iso .bar.c{cursor:pointer}
svg.iso .bar.c:hover polygon{filter:brightness(1.12) saturate(1.1)}
.rise{animation:rise .55s cubic-bezier(.2,.75,.25,1) both}
@keyframes rise{from{opacity:0;transform:translateY(16px)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.rise{animation:none}}
.notes{display:grid;gap:16px;font-size:14px}
.note .k{font-size:13px;color:var(--muted)}
.note .n{line-height:0;margin:8px 0 6px}
.note .t{color:var(--ink2)}
.keyrow{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13.5px;color:var(--ink2);align-items:center}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-1px;margin-right:6px;box-shadow:inset 0 -2px 0 rgba(0,0,0,.18)}
.clist{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:6px}
.clist button{width:100%;text-align:left;border:1px solid var(--red-line);background:var(--red-bg);border-radius:10px;padding:7px 10px;cursor:pointer;font-size:13.5px;color:var(--ink2)}
.clist button b{color:var(--red);font-weight:650}
.clist button:hover{border-color:var(--red)}
.flatwrap{overflow-x:auto;margin-top:18px;padding-top:14px;border-top:1px dashed var(--line)}
.flat{display:grid;gap:3px;align-items:center;width:max-content}
.flat .fl{font-size:13px;color:var(--muted);padding-right:10px;white-space:nowrap}
.flat .sq{width:14px;height:14px;border-radius:3px;background:#e6e0d5}
.flat .sq.c{cursor:pointer;box-shadow:inset 0 -2px 0 rgba(0,0,0,.16)}
.flat .sq.c:hover{outline:2px solid var(--ink);outline-offset:1px}

/* paper cards */
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}
.pcard{background:var(--surf);border:1px solid var(--line);border-radius:16px;padding:16px;cursor:pointer;text-align:left;display:flex;flex-direction:column;gap:10px;transition:transform .15s,box-shadow .15s,border-color .15s}
.pcard:hover{transform:translateY(-2px);border-color:var(--line2);box-shadow:0 6px 18px -10px rgba(60,45,20,.25)}
.pcard .pn{font-weight:650;font-size:15.5px;line-height:1.25}
.pcard .pid{font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.pcard .st{display:flex;justify-content:space-between;font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:9px;margin-top:auto}
.pcard .st b{color:var(--ink);font-variant-numeric:tabular-nums}
.dec{font-weight:650;font-size:13.5px}
.dec.r{color:var(--red)} .dec.b{color:var(--blue)}
.sqs{display:flex;gap:3px;flex-wrap:wrap}
.sqs i{width:14px;height:14px;border-radius:3px;box-shadow:inset 0 -2px 0 rgba(0,0,0,.18);cursor:pointer}

/* honeycomb */
.bands{overflow-x:auto}
.band{display:grid;grid-template-columns:150px minmax(0,1fr);align-items:center;gap:16px;padding:9px 0;border-bottom:1px solid var(--line)}
.band:last-child{border-bottom:0}
.band .bl{font-weight:600;font-size:14px;cursor:pointer}
.band .bl small{display:block;font-weight:400;color:var(--muted);font-size:13px}
svg.hex polygon.c{cursor:pointer}
svg.hex polygon.c:hover{filter:brightness(1.15)}

/* labels */
.badge{display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:650;padding:2px 10px 2px 8px;border-radius:999px;white-space:nowrap;border:1px solid transparent}
.badge::before{content:"";width:8px;height:8px;border-radius:2px;background:currentColor}
.v-Verified{color:var(--blue);background:var(--blue-bg);border-color:var(--blue-line)}
.v-Contradicted{color:var(--red);background:var(--red-bg);border-color:var(--red-line)}
.v-Cannot{color:#6f685c;background:var(--grey-bg);border-color:var(--line2)}
.sev-critical{color:#fff;background:var(--red);border-color:var(--red)}
.sev-critical::before{background:#fff}
.sev-major{color:var(--red);background:var(--red-bg);border-color:var(--red-line)}
.sev-minor{color:#6f685c;background:var(--grey-bg);border-color:var(--line2)}
.pill{font-size:12.5px;color:var(--muted);border:1px solid var(--line2);border-radius:999px;padding:0 8px;white-space:nowrap;display:inline-block;margin:2px 2px 0 0}
.pill.go{cursor:pointer;background:var(--surf)}.pill.go:hover{color:var(--blue);border-color:var(--blue)}

/* dossier sections */
.card{background:var(--surf);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:10px 0}
.claim{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:22px}
@container (max-width:860px){.claim{grid-template-columns:1fr}}
.claim .hd{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.claim .id{font-weight:700;font-variant-numeric:tabular-nums}
.claim .stmt{font-size:16px;color:var(--ink);margin:0 0 6px}
.claim .rep{font-size:13.5px;color:var(--muted)}
.claim .as{border-left:1px solid var(--line);padding-left:22px}
@container (max-width:860px){.claim .as{border-left:0;padding-left:0;border-top:1px solid var(--line);padding-top:12px}}
.ev{margin-top:10px;color:var(--ink2);font-size:14.5px}
.cols3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
@container (max-width:900px){.cols3{grid-template-columns:1fr}}
.cols2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
@container (max-width:760px){.cols2{grid-template-columns:1fr}}
.colh{font-weight:650;display:flex;justify-content:space-between;align-items:center;margin:4px 0 6px}
.kv{display:grid;grid-template-columns:120px minmax(0,1fr);gap:6px 14px;font-size:14.5px}
.kv div:nth-child(odd){color:var(--muted)}
.kv > div{min-width:0;overflow-wrap:anywhere}
@container (max-width:480px){.kv{grid-template-columns:1fr;gap:2px}.kv div:nth-child(even){margin-bottom:10px}}
.cites{margin:8px 0 0;padding:0;list-style:none}
.cite{display:block;width:100%;text-align:left;border:1px solid var(--line);background:var(--surf2);border-radius:10px;padding:7px 11px;margin:6px 0;cursor:pointer}
.cite:hover{border-color:var(--blue-line);background:#f6f8ff}
.cite.active{border-color:var(--red);background:var(--red-bg)}
.cite .loc{font-size:12.5px;color:var(--blue);font-weight:600;overflow-wrap:anywhere}
.cite .q{font-size:14px;color:var(--ink2);display:block;margin-top:2px;overflow-wrap:anywhere}
.nocite{font-size:13px;color:var(--muted);font-style:italic}
.scroll{overflow-x:auto}
table.grid{border-collapse:collapse;width:100%;font-size:14px}
table.grid th,table.grid td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
table.grid th{font-size:13px;color:var(--muted);font-weight:600}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
ol.q{margin:0;padding-left:22px} ol.q li{margin:0 0 12px;color:var(--ink2)}
.footer{color:var(--muted);font-size:13px;margin-top:44px;border-top:1px solid var(--line);padding-top:14px}
.warn{border-color:var(--red-line);background:var(--red-bg)}

/* evidence */
aside .head{position:sticky;top:0;background:rgba(255,253,249,.95);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);padding:14px 18px;z-index:2;display:flex;gap:12px;align-items:flex-start}
aside .head .t{font-weight:650}
aside .head .s{font-size:13px;color:var(--blue);margin-top:2px;overflow-wrap:anywhere}
aside .x{margin-left:auto;border:1px solid var(--line);background:var(--surf2);border-radius:10px;width:34px;height:34px;cursor:pointer;font-size:18px;line-height:1;flex:none}
aside .x:hover{border-color:var(--ink)}
aside .body{padding:16px 18px}
.quotebox{border:1px solid var(--red-line);border-left:3px solid var(--red);background:var(--red-bg);padding:10px 12px;margin:0 0 14px;font-size:14.5px;border-radius:4px 10px 10px 4px}
.pagewrap{position:relative;width:100%;border:1px solid var(--line2);border-radius:10px;overflow:hidden;background:#fff;box-shadow:0 10px 30px -18px rgba(60,45,20,.4)}
.pagewrap img{display:block;width:100%;height:auto}
.hl{position:absolute;background:rgba(240,71,26,.26);mix-blend-mode:multiply;border-radius:2px;outline:1.5px solid rgba(240,71,26,.85)}
pre.code{margin:0;font:12.5px/1.6 var(--mono);background:var(--surf2);border:1px solid var(--line);border-radius:10px;overflow:auto;padding:10px 0}
pre.code .ln{display:block;padding:0 14px;white-space:pre;border-left:3px solid transparent}
pre.code .ln.hit{background:var(--red-bg);border-left-color:var(--red)}
pre.code .n{display:inline-block;width:44px;color:#a39c90;user-select:none}
table.sheet{border-collapse:collapse;font:12.5px var(--mono);width:100%}
table.sheet td,table.sheet th{border:1px solid var(--line);padding:4px 7px;white-space:nowrap;max-width:220px;overflow:hidden;text-overflow:ellipsis}
table.sheet th{background:var(--surf2);color:var(--muted);font-weight:500}
table.sheet tr.hit td{background:var(--red-bg)}
table.sheet td.hitcell{background:var(--red) !important;color:#fff;font-weight:700}

/* tooltip */
#tip{position:fixed;z-index:50;pointer-events:none;max-width:340px;background:var(--surf);border:1px solid var(--line2);border-radius:12px;
  padding:10px 12px;font-size:13.5px;color:var(--ink2);box-shadow:0 14px 34px -14px rgba(40,30,10,.35);opacity:0;transition:opacity .08s}
#tip.on{opacity:1}
#tip .tt{font-weight:650;color:var(--ink);margin-bottom:3px;display:flex;align-items:center;gap:6px}

.dots .off{opacity:.07}
@media (max-width:1000px){
  body{overflow:auto}
  .app{display:block;height:auto}
  nav{border-right:0;border-bottom:1px solid var(--line);display:flex;gap:6px;overflow-x:auto;padding:10px}
  nav .sep{display:none} nav button{flex:none;width:auto;max-width:240px}
  main{overflow:visible}
  aside{position:fixed;inset:0 0 0 auto;width:min(560px,94vw);z-index:20;box-shadow:-20px 0 40px rgba(40,30,10,.25)}
  .app:not(.ev) aside{display:none}
  header .hint{display:none}
  header .coll{min-width:0}
}
@media (max-width:560px){header .coll{display:none}}
</style>
</head>
<body>
<header>
  <div class="mark" aria-hidden="true"><i></i><i class="e"></i><i class="o"></i><i class="e"></i><i></i><i class="e"></i><i></i><i class="e"></i><i></i></div>
  <span id="wordmark"></span>
  <span class="coll" id="coll"></span>
  <span class="hint">Click any block, hexagon or quote to open its source</span>
</header>
<div class="app" id="app">
  <nav id="nav"></nav>
  <main id="main"></main>
  <aside id="aside"></aside>
</div>
<div id="tip"></div>
<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CITES = [];  // index -> citation object of the current view
const RUBRIC = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"};
const label = e => (e && (e.label || RUBRIC[e.verdict] || e.verdict)) || "";  // rubric label (pipeline.assign_rubric_labels)
const LCOL = {"Verified": "#2a55e5", "Contradicted": "#f0471a", "Cannot be assessed": "#c8c0b1"};
const lcol = l => LCOL[l] || LCOL["Cannot be assessed"];
const vclass = v => "v-" + String(v || "").split(" ")[0];
const badge = e => { const l = label(e) || "Cannot be assessed", v = (e && e.verdict) || "";
  return `<span class="badge ${vclass(l)}" title="${esc(e && e.label_basis || "")}">${esc(l)}</span>` +
         (v && RUBRIC[v] !== l ? ` <span class="muted small">detail: ${esc(v)}</span>` : ""); };
const sev = s => `<span class="badge sev-${esc(s)}">${esc(s)}</span>`;
const hot = d => /reject|major/i.test(d || "");
const short = d => { const p = d.paper_id.replace(/^\d+[_ -]*/, "").split(/[_ ]+/); return (p.slice(0, 2).join(" ") || d.paper_id); };
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

// ---- 5x7 dot-matrix font
const FONT = (() => {
  const g = {
    "0":"01110 10001 10011 10101 11001 10001 01110","1":"00100 01100 00100 00100 00100 00100 01110",
    "2":"01110 10001 00001 00010 00100 01000 11111","3":"11110 00001 00001 01110 00001 00001 11110",
    "4":"00010 00110 01010 10010 11111 00010 00010","5":"11111 10000 11110 00001 00001 10001 01110",
    "6":"00110 01000 10000 11110 10001 10001 01110","7":"11111 00001 00010 00100 01000 01000 01000",
    "8":"01110 10001 10001 01110 10001 10001 01110","9":"01110 10001 10001 01111 00001 00010 01100",
    "A":"01110 10001 10001 11111 10001 10001 10001","B":"11110 10001 10001 11110 10001 10001 11110",
    "C":"01110 10001 10000 10000 10000 10001 01110","D":"11100 10010 10001 10001 10001 10010 11100",
    "E":"11111 10000 10000 11110 10000 10000 11111","F":"11111 10000 10000 11110 10000 10000 10000",
    "G":"01110 10001 10000 10111 10001 10001 01111","H":"10001 10001 10001 11111 10001 10001 10001",
    "I":"01110 00100 00100 00100 00100 00100 01110","J":"00111 00010 00010 00010 00010 10010 01100",
    "K":"10001 10010 10100 11000 10100 10010 10001","L":"10000 10000 10000 10000 10000 10000 11111",
    "M":"10001 11011 10101 10101 10001 10001 10001","N":"10001 10001 11001 10101 10011 10001 10001",
    "O":"01110 10001 10001 10001 10001 10001 01110","P":"11110 10001 10001 11110 10000 10000 10000",
    "Q":"01110 10001 10001 10001 10101 10010 01101","R":"11110 10001 10001 11110 10100 10010 10001",
    "S":"01111 10000 10000 01110 00001 00001 11110","T":"11111 00100 00100 00100 00100 00100 00100",
    "U":"10001 10001 10001 10001 10001 10001 01110","V":"10001 10001 10001 10001 10001 01010 00100",
    "W":"10001 10001 10001 10101 10101 10101 01010","X":"10001 10001 01010 00100 01010 10001 10001",
    "Y":"10001 10001 10001 01010 00100 00100 00100","Z":"11111 00001 00010 00100 01000 10000 11111",
    ".":"00000 00000 00000 00000 00000 01100 01100",",":"00000 00000 00000 00000 01100 00100 01000",
    "$":"00100 01111 10100 01110 00101 11110 00100","%":"11000 11001 00010 00100 01000 10011 00011",
    "/":"00000 00001 00010 00100 01000 10000 00000","-":"00000 00000 00000 11111 00000 00000 00000",
    ":":"00000 01100 01100 00000 01100 01100 00000","+":"00000 00100 00100 11111 00100 00100 00000",
    " ":"00000 00000 00000 00000 00000 00000 00000"};
  for (const k in g) g[k] = g[k].split(" ");
  return g;
})();
function dots(str, cell = 5, ghost = true){
  str = String(str ?? "").toUpperCase();
  let x = 0, out = "";
  for (const ch of str){
    const g = FONT[ch] || FONT[" "];
    for (let r = 0; r < 7; r++) for (let c = 0; c < 5; c++){
      const on = g[r][c] === "1";
      if (on || ghost) out += `<rect x="${x + c*cell}" y="${r*cell}" width="${cell-1}" height="${cell-1}" rx="${cell > 3 ? 1.2 : .5}"${on ? "" : ' class="off"'}/>`;
    }
    x += 6 * cell;
  }
  const w = Math.max(1, x - cell);
  return `<svg class="dots" viewBox="0 0 ${w} ${7*cell}" width="${w}" height="${7*cell}" fill="currentColor" role="img" aria-label="${esc(str)}">${out}</svg>`;
}

// ---- citations
function key(c){ return `${c.paper_id||""}|${c.source||""}|${c.page||0}|${c.quote||""}`; }
function locText(c){
  const p = [c.source];
  if (c.page) p.push("p. " + c.page);
  if (c.locator) p.push(c.locator);
  return p.filter(Boolean).join(" · ");
}
function citeList(cs, showPid){
  if (!cs || !cs.length) return `<div class="nocite">No verifiable source location</div>`;
  return `<ul class="cites">` + cs.map(c => {
    const i = CITES.push(c) - 1;
    const q = (c.quote || "").length > 230 ? c.quote.slice(0, 227) + "…" : (c.quote || "");
    return `<li><button class="cite" data-i="${i}"><span class="loc">${showPid ? esc(c.paper_id) + " · " : ""}${esc(locText(c))}</span>` +
           (q ? `<span class="q">“${esc(q)}”</span>` : "") + `</button></li>`;
  }).join("") + `</ul>`;
}
function allCites(o, out){
  if (Array.isArray(o)) o.forEach(x => allCites(x, out));
  else if (o && typeof o === "object"){
    if (typeof o.source === "string" && "quote" in o) out.push(o);
    else for (const [k, v] of Object.entries(o)) if (k !== "run") allCites(v, out);
  }
  return out;
}
const uniq = cs => { const s = new Set(), out = []; for (const c of cs){ const k = key(c); if (c.source && !s.has(k)){ s.add(k); out.push(c); } } return out; };
const TABLE_EXT = /\.(csv|tsv|xlsx|xls|xlsm|ods|dta|sav|parquet|feather|rda|rdata|rds)$/i;
const KINDS = [["paper", "Paper text", "#2a55e5"], ["supp", "Supplementary PDF", "#8fa9f6"],
               ["data", "Data table", "#14318f"], ["repro", "Reproduction script or output", "#f0a23a"],
               ["other", "Code or text file", "#a99f8e"]];
const KCOL = Object.fromEntries(KINDS.map(k => [k[0], k[2]]));
function paperCites(d){
  const cs = uniq(allCites({claims: d.claims, review: d.review, automated_checks: (d.automated_checks || []).map(a => a.citation)}, []));
  const pdfN = {};
  for (const c of cs) if (/\.pdf$/i.test(c.source)) pdfN[c.source] = (pdfN[c.source] || 0) + 1;
  const main = Object.keys(pdfN).sort((a, b) => (b === "paper.pdf") - (a === "paper.pdf") || pdfN[b] - pdfN[a])[0];
  for (const c of cs){
    const s = c.source;
    c._k = s.startsWith("repro/") ? "repro" : /\.pdf$/i.test(s) ? (s === main ? "paper" : "supp") : TABLE_EXT.test(s) ? "data" : "other";
  }
  const order = Object.fromEntries(KINDS.map((k, i) => [k[0], i]));
  return cs.sort((a, b) => order[a._k] - order[b._k] || (a.page || 0) - (b.page || 0));
}
function evMap(d){ const m = {}; for (const e of ((d.review || {}).evidence_check || [])) m[e.claim_id] = e; return m; }
function counts(d){
  const ev = (d.review || {}).evidence_check || [];
  const n = v => ev.filter(e => label(e) === v).length;
  return {V:n("Verified"), X:n("Contradicted"), C:n("Cannot be assessed"), T:ev.length};
}
function claimQuotes(d, id){
  const r = d.review || {}, cl = (d.claims || []).find(c => c.id === id) || {}, e = evMap(d)[id] || {};
  const cs = [...(cl.citations || [])];
  for (const x of (e.evidence || [])) cs.push(...(x.citations || []));
  for (const p of (r.documented_problems || [])) if ((p.claim_ids || []).includes(id)) cs.push(...(p.citations || []));
  const dcc = r.data_code_check || {};
  for (const x of [...(dcc.verified || []), ...(dcc.failed || [])]) if ((x.claim_ids || []).includes(id)) cs.push(...(x.citations || []));
  return uniq(cs);
}
function flaggedKeys(d){
  const r = d.review || {}, s = new Set(), add = cs => (cs || []).forEach(c => s.add(key(c)));
  for (const p of (r.documented_problems || [])) if (p.severity !== "minor") add(p.citations);
  for (const x of ((r.data_code_check || {}).failed || [])) add(x.citations);
  for (const e of (r.evidence_check || [])) for (const x of (e.evidence || [])) if (x.effect === "contradicts") add(x.citations);
  return s;
}

// ---- isometric bars (GitHub-style skyline); rows run down-left, columns down-right
const FLOOR = "#e7e1d6";
function mix(hex, f){
  const n = parseInt(hex.slice(1), 16), ch = [n >> 16, (n >> 8) & 255, n & 255].map(x => Math.round(f < 0 ? x * (1 + f) : x + (255 - x) * f));
  return `rgb(${ch[0]},${ch[1]},${ch[2]})`;
}
const pts = a => a.map(p => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ");
function isoSVG(W, o, anim){
  const rows = o.rows.length, cols = Math.max(1, o.cols), pad = 12;
  const labelW = Math.min(170, Math.max(80, W * .17));
  const tw = Math.max(14, Math.min(o.maxTw || 64, (W - labelW - 2 * pad) / ((cols + rows) / 2)));
  const th = tw / 2, hw = tw / 2 * .86, hh = th / 2 * .86;
  const maxV = Math.max(1, ...o.cells.map(c => c.v || 0));
  const maxH = Math.max(70, Math.min(o.maxH || 180, W * .3));
  const hOf = c => c.v ? Math.max(6, c.v / maxV * maxH) : (c.color ? 3 : 0);
  const top = Math.max(20, ...o.cells.map(hOf)) + 8;
  const gridW = (cols + rows) * tw / 2 + labelW;
  const ox = pad + rows * tw / 2 + Math.max(0, (W - 2 * pad - gridW) / 2), oy = top + pad;
  const H = Math.ceil(oy + (cols + rows) * th / 2 + 30);
  const cells = [...o.cells].sort((a, b) => (a.c + a.r) - (b.c + b.r) || a.r - b.r);
  let out = "";
  cells.forEach((c, k) => {
    const x = ox + (c.c - c.r) * tw / 2, y = oy + (c.c + c.r) * th / 2 + th / 2, h = hOf(c);
    if (!h){ out += `<polygon points="${pts([[x, y - hh], [x + hw, y], [x, y + hh], [x - hw, y]])}" fill="${FLOOR}"/>`; return; }
    const cy = y - h, col = c.color;
    out += `<g class="bar${c.attrs ? " c" : ""}${anim ? " rise" : ""}" style="animation-delay:${Math.min(800, k * 9)}ms" ${c.attrs || ""}>` +
      `<polygon points="${pts([[x - hw, cy], [x, cy + hh], [x, y + hh], [x - hw, y]])}" fill="${mix(col, -.12)}"/>` +
      `<polygon points="${pts([[x, cy + hh], [x + hw, cy], [x + hw, y], [x, y + hh]])}" fill="${mix(col, -.26)}"/>` +
      `<polygon points="${pts([[x, cy - hh], [x + hw, cy], [x, cy + hh], [x - hw, cy]])}" fill="${col}"/></g>`;
  });
  // row names at the far end of each row, column names along the front edge
  const gap = Math.max(th / 2, 15);  // keep row names apart when the chart is small
  o.rows.forEach((lab, r) => {
    const x = ox + (cols - .15 - r) * tw / 2, y = oy + (cols - .15) * th / 2 + r * gap + th / 2 + 5;
    out += `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}">${esc(lab)}</text>`;
  });
  (o.colLabels || []).forEach((lab, c) => { if (!lab) return;
    const x = ox + (c - rows + 1) * tw / 2 - hw * .55, y = oy + (c + rows - 1) * th / 2 + th / 2 + hh + 15;
    out += `<text class="cl" x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle">${esc(lab)}</text>`; });
  return `<svg class="iso" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(o.aria || "")}">${out}</svg>`;
}
function flatGrid(o){
  let h = `<div class="flat" style="grid-template-columns:auto repeat(${o.cols},14px)">`;
  [...o.rows.keys()].reverse().forEach(r => {  // front row of the 3D chart on top, as it is read
    h += `<div class="fl">${esc(o.rows[r])}</div>`;
    for (let c = 0; c < o.cols; c++){
      const cell = o.cells.find(x => x.r === r && x.c === c);
      h += cell && cell.v ? `<span class="sq c" style="background:${cell.color}" ${cell.attrs || ""}></span>` :
           cell && cell.color ? `<span class="sq" style="background:${cell.color};opacity:.55" ${cell.attrs || ""}></span>` : `<span class="sq"></span>`;
    }
  });
  return h + `</div>`;
}
// charts are drawn at their real width and redrawn when it changes
let OBS = [];
function mountCharts(){
  document.querySelectorAll("[data-chart]").forEach(el => {
    const spec = CHARTS[el.dataset.chart]; let first = true, lastW = 0;
    const ro = new ResizeObserver(() => { const W = Math.floor(el.clientWidth); if (!W || W === lastW) return; lastW = W;
      el.innerHTML = isoSVG(W, spec, first); first = false; });
    ro.observe(el); OBS.push(ro);
  });
}
const CHARTS = {};

// ---- honeycomb: one hexagon per verified quote
function honeycomb(cs, rows = 4, R = 12){
  const W = Math.sqrt(3) * R, H = 1.5 * R, n = cs.length, cols = Math.max(8, Math.ceil(n / rows) + 2);
  const hex = (cx, cy) => [0,1,2,3,4,5].map(i => { const a = Math.PI / 180 * (60 * i - 90);
    return `${(cx + (R - .7) * Math.cos(a)).toFixed(1)},${(cy + (R - .7) * Math.sin(a)).toFixed(1)}`; }).join(" ");
  let out = "";
  for (let col = 0; col < cols; col++) for (let r = 0; r < rows; r++){
    const idx = col * rows + r, cx = W / 2 + col * W + (r % 2) * W / 2, cy = R + r * H;
    if (idx < n){
      const c = cs[idx], i = CITES.push(c) - 1, f = KCOL[c._k];
      out += `<polygon points="${hex(cx, cy + 2)}" fill="${mix(f, -.3)}"/><polygon class="c" data-i="${i}" data-tipc="${i}" points="${hex(cx, cy)}" fill="${f}"/>`;
    } else out += `<polygon points="${hex(cx, cy)}" fill="${FLOOR}"/>`;
  }
  const w = cols * W + W / 2, h = 2 * R + (rows - 1) * H + 3;
  return `<svg class="hex" width="${w.toFixed(0)}" height="${h.toFixed(0)}" viewBox="0 0 ${w.toFixed(1)} ${h.toFixed(1)}">${out}</svg>`;
}
function claimSquares(d){
  const ev = evMap(d);
  return `<span class="sqs">` + (d.claims || []).map(c => { const l = label(ev[c.id]) || "Cannot be assessed";
    return `<i style="background:${lcol(l)}" data-claim="${esc(c.id)}" data-pid="${esc(d.paper_id)}" data-tip="${esc(c.id + " · " + l)}" data-tipb="${esc(c.statement || "")}"></i>`; }).join("") + `</span>`;
}

// ---- views
function renderNav(active){
  let h = `<button data-v="summary" class="${active==="summary"?"active":""}"><div class="pn">Collection</div>` +
          `<div class="ps">${plural(D.dossiers.length, "paper")} · claim landscape</div></button><div class="sep">Papers</div>`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {};
    h += `<button data-v="${esc(d.paper_id)}" class="${active===d.paper_id?"active":""}"><div class="pn">${esc(short(d))}</div>` +
         `<div class="ps">${claimSquares(d)}<span class="dec ${hot(r.decision) ? "r" : "b"}">${esc(r.decision||"")}</span></div></button>`;
  }
  $("#nav").innerHTML = h;
}

function renderSummary(){
  const S = (D.collection || {}).summary || {};
  const run = (D.run||{}).run || (D.collection||{}).run || {};
  const tot = {V:0, X:0, C:0, T:0, cit:0, rej:0};
  for (const d of D.dossiers){
    const c = counts(d); for (const k of ["V","X","C","T"]) tot[k] += c[k];
    tot.cit += (d.run||{}).citations_verified || 0; tot.rej += (d.run||{}).citations_rejected || 0;
  }
  const fresh = run.seconds && !(run.reused_dossiers||[]).length;
  let h = `<div class="top"><div><h1>${tot.X ? `${tot.X} of ${tot.T} claims contradicted` : tot.T ? `No claim contradicted` : `No claims assessed`}<span class="soft"> across ${plural(D.dossiers.length, "paper")}</span></h1>` +
    `<p class="lede">${tot.cit} quotes checked word for word against the source files, ${tot.rej ? `${tot.rej} rejected` : "none rejected"}. ` +
    `${tot.V} claims verified and ${tot.C} that the supplied material cannot settle.${fresh ? ` Reviewed in ${Math.round(run.seconds)} s for about $${Number(run.cost_usd || 0).toFixed(2)}.` : ""}</p></div>` +
    `<div class="figs"><div class="fig1"><div class="v b">${dots(tot.cit)}</div><div class="l">verified quotes</div></div>` +
    `<div class="fig1"><div class="v${tot.rej ? " r" : ""}">${dots(tot.rej)}</div><div class="l">rejected</div></div>` +
    (fresh ? `<div class="fig1"><div class="v">${dots(Math.round(run.seconds))}</div><div class="l">seconds</div></div>` +
             `<div class="fig1"><div class="v">${dots("$" + Number(run.cost_usd || 0).toFixed(2))}</div><div class="l">estimated cost</div></div>` : "") + `</div></div>`;

  // claim landscape: papers x claims, height = verified quotes behind the claim, colour = label
  const cells = [], contra = [];
  let cols = 0, best = null;
  D.dossiers.forEach((d, r) => {
    const ev = evMap(d); cols = Math.max(cols, (d.claims || []).length);
    const n = (d.run || {}).citations_verified || 0; if (!best || n > best.n) best = {d, n};
    (d.claims || []).forEach((cl, c) => {
      const l = label(ev[cl.id]) || "Cannot be assessed", q = claimQuotes(d, cl.id).length;
      if (l === "Contradicted") contra.push({d, cl});
      cells.push({r, c, v: q, color: lcol(l), attrs: `data-claim="${esc(cl.id)}" data-pid="${esc(d.paper_id)}" ` +
        `data-tip="${esc(`${short(d)} · ${cl.id} · ${l} · ${plural(q, "quote")}`)}" data-tipb="${esc(cl.statement || "")}"`});
    });
  });
  D.dossiers.forEach((d, r) => { for (let c = (d.claims || []).length; c < cols; c++) cells.push({r, c, v: 0}); });
  CHARTS.land = {rows: D.dossiers.map(short), cols, cells, colLabels: [...Array(cols).keys()].map(i => "C" + (i + 1)), maxTw: 96, maxH: 230,
                 aria: "Claim landscape: one block per claim, height is the number of verified quotes, colour is the label"};
  if (!cols) h += `<div class="card" style="margin-top:22px">No claims were extracted from any paper, so there is no claim landscape to draw. Each paper's page says why.</div>`;
  else h += `<div class="panel"><div class="ph"><h2>Claim landscape</h2><span class="sub">One block per claim. Height: verified quotes behind its assessment. Colour: the judging label.</span></div>` +
    `<div class="chartrow"><div class="chart" data-chart="land"></div><div class="notes">` +
    `<div class="keyrow">${Object.entries(LCOL).map(([l, c]) => `<span><span class="sw" style="background:${c}"></span>${l}</span>`).join("")}</div>` +
    (best ? `<div class="note"><div class="k">Most evidence</div><div class="t"><b>${esc(short(best.d))}</b>, ${best.n} verified quotes</div></div>` : "") +
    `<div class="note"><div class="k">Contradicted claims</div>${contra.length ? `<ul class="clist">` + contra.map(x =>
        `<li><button data-claim="${esc(x.cl.id)}" data-pid="${esc(x.d.paper_id)}"><b>${esc(short(x.d))} ${esc(x.cl.id)}</b> ${esc((x.cl.statement || "").slice(0, 90))}${(x.cl.statement || "").length > 90 ? "…" : ""}</button></li>`).join("") + `</ul>`
        : `<div class="t">None</div>`}</div>` +
    `</div></div><div class="flatwrap">${flatGrid(CHARTS.land)}</div></div>`;

  // paper cards
  h += `<h2>Papers</h2><div class="cards">`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {}, c = counts(d), run = d.run || {}, probs = (d.review||{}).documented_problems || [];
    h += `<button class="pcard" data-go="${esc(d.paper_id)}"><div><div class="pn">${esc(short(d))}</div><div class="pid">${esc(d.paper_id)}</div></div>` +
         `<span class="dec ${hot(r.decision) ? "r" : "b"}">${esc(r.decision || "")} <span class="muted" style="font-weight:400">· ${esc(r.confidence || "")} confidence</span></span>` +
         `${claimSquares(d)}<div class="small muted">${c.V} verified · ${c.X} contradicted · ${c.C} cannot be assessed</div>` +
         `<div class="st"><span><b>${run.citations_verified || 0}</b> quotes</span><span><b>${probs.filter(p => p.severity !== "minor").length}</b> major problems</span></div></button>`;
  }
  h += `</div>`;

  // honeycomb of quotes
  const kindN = Object.fromEntries(KINDS.map(k => [k[0], 0]));
  let bands = "";
  for (const d of D.dossiers){
    const cs = paperCites(d); for (const c of cs) kindN[c._k]++;
    bands += `<div class="band"><div class="bl" data-go="${esc(d.paper_id)}">${esc(short(d))}<small>${plural(cs.length, "distinct quote")}</small></div><div>${honeycomb(cs)}</div></div>`;
  }
  h += `<div class="panel"><div class="ph"><h2>Where the quotes come from</h2><span class="sub">One hexagon per distinct verified quote, by the kind of file it was found in.</span></div>` +
       `<div class="keyrow" style="margin:12px 0 6px">${KINDS.filter(k => kindN[k[0]]).map(k => `<span><span class="sw" style="background:${k[2]}"></span>${k[1]} <span class="muted">${kindN[k[0]]}</span></span>`).join("")}</div>` +
       `<div class="bands">${bands}</div></div>`;

  // collection findings
  const box = (title, items, f) => `<div class="card"><h3>${title}</h3>` + (items && items.length ? items.map(x => `<div style="margin-bottom:12px">${f(x)}${citeList(x.citations, true)}</div>`).join("") : `<div class="muted">None identified.</div>`) + `</div>`;
  const pidShort = p => { const d = D.dossiers.find(x => x.paper_id === p); return d ? short(d) : p; };
  const pidPills = list => (list || []).map(p => `<span class="pill go" data-go="${esc(p)}" title="${esc(p)}">${esc(pidShort(p))}</span>`).join(" ");
  const ids = x => pidPills(x.paper_ids);
  if (S.overview) h += `<h2>What the collection shows</h2><p style="max-width:80ch;font-size:16px">${esc(S.overview)}</p>`;
  const ov = (D.collection||{}).overlaps || {}, oc = S.overlap_citations || {};
  h += `<div class="cols2">` +
    box("Conflicting findings across papers", S.conflicting_findings, x => `${esc(x.description)} ${ids(x)}`) +
    box("Studies that share data or resources", S.shared_data, x => `<b>${esc(x.resource)}</b>: ${esc(x.evidence)} ${ids(x)}`) +
    box("Common weaknesses", S.common_weaknesses, x => `${esc(x.issue)} ${ids(x)}`) +
    box("Further evidence needed", S.further_evidence_needed, x => `${esc(x.need)} ${ids(x)}`) + `</div>`;
  h += `<div class="card"><h3>Overlap detection by file hash, cohort name and accession ID</h3>` +
    (Object.keys(ov).length ? Object.entries(ov).map(([k, v]) => `<div><b>${esc(k)}</b> ${pidPills(v)}${citeList(oc[k], true)}</div>`).join("")
      : `<div class="muted">No data file, cohort name or accession ID appears in more than one paper.</div>`) + `</div>`;
  h += `<div class="footer">Run: ${esc(run.seconds)} s · estimated cost $${Number(run.cost_usd||0).toFixed(3)} · ${plural(run.papers || D.dossiers.length, "paper")} · ${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", ") || run.model || "")}</div>`;
  $("#main").innerHTML = `<div class="wrap">${h}</div>`;
}

function skyline(d){
  // rows: the paper's pages (back, the tallest), supplementary PDF pages, data tables, reproduction steps, other files (front)
  const cs = paperCites(d), flag = flaggedKeys(d);
  const groups = Object.fromEntries(KINDS.map(k => [k[0], new Map()]));
  const mainSrc = (cs.find(c => c._k === "paper") || {}).source;
  let N = 0;
  if (mainSrc) for (const [k, p] of Object.entries(D.pages || {})) if (k.startsWith(d.paper_id + "|" + mainSrc + "|")) N = Math.max(N, p.n || 0);
  N = Math.max(N, ...cs.filter(c => c._k === "paper").map(c => c.page || 0), 0);
  for (let p = 1; p <= N; p++) groups.paper.set("p" + p, {lab: "page " + p, cs: []});
  for (const s of (d.reproduction_steps || [])) groups.repro.set("s" + (+s.step), {lab: "step " + s.step, cs: []});
  for (const c of cs){
    let k, lab;
    if (c._k === "paper"){ k = "p" + (c.page || 1); lab = "page " + (c.page || 1); }
    else if (c._k === "supp"){ k = c.source + "|" + (c.page || 0); lab = c.source.split("/").pop() + " p. " + (c.page || ""); }
    else if (c._k === "data"){ const m = /sheet\s*['"]?([^'",]+)/i.exec(c.locator || ""); k = c.source + "|" + (m ? m[1].trim() : ""); lab = c.source.split("/").pop() + (m ? ", sheet " + m[1].trim() : ""); }
    else if (c._k === "repro"){ const m = /step_(\d+)/.exec(c.source); k = m ? "s" + (+m[1]) : c.source; lab = m ? "step " + (+m[1]) : c.source; }
    else { k = c.source; lab = c.source.split("/").pop(); }
    const g = groups[c._k]; if (!g.has(k)) g.set(k, {lab, cs: []}); g.get(k).cs.push(c);
  }
  const RB = ["#b9cafb", "#7d9cf3", "#3d63ea", "#1d3fc2"], RO = ["#ffc2ab", "#ff8a5c", "#f0471a", "#c2330c"];
  const lv = v => v === 1 ? 0 : v <= 3 ? 1 : v <= 6 ? 2 : 3;
  const ROWN = {paper: "Paper", supp: "Supplement", data: "Data", repro: "Reproduction", other: "Other files"};
  const kinds = ["paper", "supp", "data", "repro", "other"].filter(k => groups[k].size);  // back to front
  let cols = 0; const cells = [], stats = {top: null, flagged: 0, pagesWith: 0, pages: N};
  kinds.forEach((k, r) => {
    [...groups[k].values()].forEach((g, c) => {
      const v = g.cs.length, fl = g.cs.some(x => flag.has(key(x)));
      if (v && (!stats.top || v > stats.top.v)) stats.top = {v, lab: (k === "paper" ? "" : ROWN[k] + ", ") + g.lab};
      if (fl) stats.flagged++;
      if (k === "paper" && v) stats.pagesWith++;
      const i = v ? CITES.push(g.cs[0]) - 1 : -1;
      cells.push({r, c, v, color: v ? (fl ? RO : RB)[lv(v)] : null,
        attrs: v ? `data-i="${i}" data-tip="${esc(`${ROWN[k]}, ${g.lab} · ${plural(v, "quote")}${fl ? " · flagged" : ""}`)}" data-tipb="${esc((g.cs[0].quote || "").slice(0, 170))}"` : ""});
    });
    cols = Math.max(cols, groups[k].size);
  });
  kinds.forEach((k, r) => { for (let c = groups[k].size; c < cols; c++) cells.push({r, c, v: 0}); });
  const colLabels = [...Array(cols).keys()].map(c => groups.paper.size && c < groups.paper.size && (c === 0 || (c + 1) % (cols > 16 ? 5 : 2) === 0) ? String(c + 1) : "");
  return {spec: {rows: kinds.map(k => ROWN[k]), cols, cells, colLabels, maxTw: 84, maxH: 200,
                 aria: "Evidence skyline: one block per page, sheet or script, height is the number of verified quotes"},
          stats, total: cs.length, RB, RO};
}

function renderPaper(d){
  const r = d.review || {}, st = d.study || {}, rec = r.recommendation || {}, c = counts(d), run = d.run || {};
  const dcc = r.data_code_check || {}, probs0 = r.documented_problems || [];
  const nv = (dcc.verified || []).length, nf = (dcc.failed || []).length, major = probs0.filter(p => p.severity !== "minor").length;
  let h = `<div class="top"><div><div class="muted small" style="margin-bottom:8px">${esc(d.paper_id)}</div>` +
    `<h1>${esc(short(d))}<span class="soft">: ${c.X ? `${c.X} of ${c.T} claims contradicted` : c.T ? `no claim contradicted` : `no claims assessed`}</span></h1>` +
    `<p class="lede">${c.T ? `${c.V} verified, ${c.C} cannot be assessed. ` : "No claims were extracted. "}${nv + nf ? `${nv} of ${nv + nf} reproductions matched the paper. ` : ""}${major ? `${plural(major, "major problem")} documented, each with its source.` : "No major problem documented."}</p></div>` +
    `<div class="figs" style="grid-template-columns:auto"><div class="fig1"><div class="v ${hot(rec.decision) ? "r" : "b"}">${dots(rec.decision || "-", 5)}</div><div class="l">Recommendation, ${esc((rec.confidence || "").toLowerCase())} confidence</div></div></div></div>`;
  if (d.error) h += `<div class="card warn"><b>Pipeline error:</b> ${esc(d.error)}</div>`;
  for (const w of (d.ingest_warnings || [])) h += `<div class="card warn"><b>Warning:</b> ${esc(w)}</div>`;
  if (rec.rationale) h += `<p style="font-size:16px;max-width:85ch;margin:16px 0 0">${esc(rec.rationale)}</p>`;

  const sk = skyline(d); CHARTS.sky = sk.spec;
  if (!sk.total) h += `<div class="card" style="margin-top:22px">No verified quote for this paper, so there is no evidence skyline to draw.</div>`;
  else h += `<div class="panel"><div class="ph"><h2>Evidence skyline</h2><span class="sub">One block per page, data sheet or reproduction step. Height: verified quotes found there. Orange: cited by a problem, a failed check or contradicting evidence.</span></div>` +
    `<div class="chartrow"><div class="chart" data-chart="sky"></div><div class="notes">` +
    `<div class="note"><div class="k">Distinct quotes verified</div><div class="n" style="color:var(--blue)">${dots(sk.total, 4)}</div></div>` +
    (sk.stats.top ? `<div class="note"><div class="k">Most cited</div><div class="t"><b>${esc(sk.stats.top.lab)}</b>, ${plural(sk.stats.top.v, "quote")}</div></div>` : "") +
    (sk.stats.pages ? `<div class="note"><div class="k">Pages of the paper with evidence</div><div class="t"><b>${sk.stats.pagesWith}</b> of ${sk.stats.pages}</div></div>` : "") +
    `<div class="note"><div class="k">Flagged locations</div><div class="t"><b style="color:var(--red)">${sk.stats.flagged}</b></div></div>` +
    `<div class="keyrow">${sk.RB.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">1 to 7+ quotes</span></div>` +
    `<div class="keyrow">${sk.RO.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">flagged</span></div>` +
    `</div></div><div class="flatwrap">${flatGrid(sk.spec)}</div></div>`;

  h += `<h2>Summary</h2><div class="cols2"><p style="margin:0;font-size:16px">${esc(d.summary)}</p><div class="card" style="margin:0"><div class="kv"><div>Design</div><div>${esc(st.design)}</div><div>Sample</div><div>${esc(st.population_and_sample_size)}</div><div>Data sources</div><div>${esc((st.data_sources||[]).join("; "))}</div></div></div></div>`;

  const ev = evMap(d);
  h += `<h2>Main claims and evidence check</h2><div class="sub">Each claim with the passage that states it, and the assessment with the evidence behind its label.</div>`;
  for (const cl of (d.claims||[])){
    const e = ev[cl.id] || {};
    h += `<div class="card claim" id="claim-${esc(cl.id)}"><div><div class="hd"><span class="id">${esc(cl.id)}</span>${badge(e)}<span class="pill">${esc(cl.importance)}</span><span class="muted small">${esc(e.confidence||"")} confidence</span></div>` +
         `<p class="stmt">${esc(cl.statement)}</p><div class="rep">Reported: ${esc(cl.reported_numbers)}</div>${citeList(cl.citations)}</div>` +
         `<div class="as">${e.rationale ? `<div style="color:var(--ink2)">${esc(e.rationale)}</div>` : `<div class="muted">No assessment.</div>`}` +
         (e.evidence || []).map(x => `<div class="ev"><span class="pill">${esc(x.effect)}</span> ${esc(x.finding)}</div>${citeList(x.citations)}`).join("") + `</div></div>`;
  }

  h += `<h2>Data and code check</h2><div class="sub">Analyses re-run in Python from the supplied files; every script and its output is saved and citable.</div><div class="cols3">`;
  for (const [k, t] of [["verified","Reproduced"],["failed","Failed or mismatched"],["not_run","Could not be run"]]){
    const items = dcc[k] || [];
    h += `<div><div class="colh"><span>${t}</span><span class="pill">${items.length}</span></div>`;
    if (!items.length) h += `<div class="muted small">None.</div>`;
    for (const x of items){
      h += `<div class="card">${esc(x.description)}`;
      if (k !== "not_run") h += `<div class="small muted" style="margin-top:6px">Reported <code>${esc(x.reported_value)}</code> · reproduced <code>${esc(x.reproduced_value)}</code></div>`;
      else h += `<div class="small muted" style="margin-top:4px">${esc(x.reason)}</div>`;
      h += citeList(x.citations) + `</div>`;
    }
    h += `</div>`;
  }
  h += `</div>`;
  const steps = d.reproduction_steps || [];
  if (steps.length){
    h += `<h3>Reproduction scripts <span class="pill">${steps.length}</span></h3><div class="scroll"><table class="grid"><tr><th>Step</th><th>Purpose</th><th>Script</th></tr>`;
    for (const s of steps){
      const i = CITES.push({paper_id:d.paper_id, source:s.file, page:0, locator:"", quote:""}) - 1;
      h += `<tr><td class="num">${s.step}</td><td>${esc(s.purpose)} ${s.ok?"":'<span class="badge sev-minor">error</span>'}</td><td><button class="cite" data-i="${i}" style="margin:0;padding:3px 9px"><span class="loc">${esc(s.file)}</span></button></td></tr>`;
    }
    h += `</table></div>`;
  }

  h += `<h2>Reporting gaps</h2><div class="sub">Problems documented in the paper, most serious first, then information that is missing.</div>`;
  const order = {critical:0, major:1, minor:2};
  const probs = [...probs0].sort((a,b) => (order[a.severity]??3) - (order[b.severity]??3));
  if (!probs.length) h += `<div class="muted">None documented.</div>`;
  for (const p of probs) h += `<div class="card"><div class="hd" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px">${sev(p.severity)}<b>${esc(p.category)}</b>${p.claim_ids&&p.claim_ids.length?`<span class="pill">affects ${esc(p.claim_ids.join(", "))}</span>`:""}</div><div style="color:var(--ink2)">${esc(p.problem)}</div>${citeList(p.citations)}</div>`;
  if ((d.automated_checks||[]).length){
    h += `<h3>Automated numeric checks</h3>`;
    for (const a of d.automated_checks) h += `<div class="card"><span class="pill">${esc(a.check)}</span> ${esc(a.detail)}${citeList([a.citation])}</div>`;
  }
  h += `<h3>Missing information</h3>`;
  if (!(r.missing_information||[]).length) h += `<div class="muted">None noted.</div>`;
  h += `<div class="cols2">` + (r.missing_information||[]).map(m => `<div class="card" style="margin:0">${esc(m.item)}<div class="small muted" style="margin-top:4px">Why it matters: ${esc(m.why_it_matters)}</div>${(m.citations||[]).length?citeList(m.citations):""}</div>`).join("") + `</div>`;
  h += `<h2>Questions for the authors</h2><ol class="q">` + (r.questions_for_authors||[]).map(q => `<li>${esc(q.question)}${(q.citations||[]).length?citeList(q.citations):""}</li>`).join("") + `</ol>`;
  h += `<h2>Recommendation</h2><div class="card"><div class="dec ${hot(rec.decision) ? "r" : "b"}" style="font-size:17px">${esc(rec.decision||"")} <span class="muted" style="font-weight:400">· ${esc(rec.confidence||"")} confidence</span></div><p style="margin:6px 0 0">${esc(rec.rationale||"")}</p></div>`;
  h += `<div class="footer">${run.citations_verified||0} citations verified word for word against the source files, ${run.citations_rejected||0} rejected and removed. ` +
       `Page numbers are PDF page indices. Run: ${esc(run.seconds)} s · estimated $${Number((run.usage||{}).cost_usd||0).toFixed(3)} · ` +
       `${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", "))}` +
       `${(d.postprocessing_notes||[]).length ? "<br>Post-processing: " + esc(d.postprocessing_notes.join("; ")) : ""}</div>`;
  $("#main").innerHTML = `<div class="wrap">${h}</div>`;
}

function closeEvidence(){
  $("#app").classList.remove("ev");
  document.querySelectorAll(".cite.active, .active-src").forEach(b => b.classList.remove("active", "active-src"));
}
function showEvidence(c, btn){
  document.querySelectorAll(".cite.active").forEach(b => b.classList.remove("active"));
  if (btn && btn.classList.contains("cite")) btn.classList.add("active");
  $("#app").classList.add("ev");
  const e = D.evidence[key(c)];
  let body = c.quote ? `<div class="quotebox">“${esc(c.quote)}”</div>` : "";
  if (!e || e.kind === "missing"){
    body += `<div class="muted" style="padding:30px 4px">Source preview not available${e && e.error ? " (" + esc(e.error) + ")" : ""}.</div>`;
  } else if (e.kind === "pdf"){
    const p = D.pages[e.page];
    body += `<div class="pagewrap"><img src="${esc(p.img)}" alt="page ${esc(c.page)}">` +
      e.rects.map(r => `<div class="hl" style="left:${r[0]*100}%;top:${r[1]*100}%;width:${r[2]*100}%;height:${r[3]*100}%"></div>`).join("") + `</div>`;
    if (!e.rects.length) body += `<div class="muted small" style="margin-top:8px">The passage was verified in the page text, but its exact position could not be drawn on the image.</div>`;
  } else if (e.kind === "text"){
    const txt = D.files[e.file] || "", off = e.offset || 0, hits = new Set(e.lines || []);
    body += `<pre class="code">` + txt.split("\n").map((l, i) => `<span class="ln${hits.has(i+1)?" hit":""}"><span class="n">${i+1+off}</span>${esc(l)}</span>`).join("") + `</pre>`;
  } else if (e.kind === "table"){
    if (!e.rows || !e.rows.length) body += `<div class="muted">${esc(e.note || "")}</div>`;
    else {
      body += `<div class="muted small" style="margin-bottom:8px">Sheet '${esc(e.sheet)}', ${e.nrows} rows</div><div class="scroll"><table class="sheet"><tr><th></th>${e.header.map(x=>`<th>${esc(x)}</th>`).join("")}</tr>` +
        e.rows.map(row => `<tr class="${row[0]===e.row?"hit":""}"><th>${row[0]}</th>${row.slice(1).map((v,j)=>`<td class="${row[0]===e.row&&j===e.col?"hitcell":""}" title="${esc(v)}">${esc(v)}</td>`).join("")}</tr>`).join("") + `</table></div>`;
    }
  }
  $("#aside").innerHTML = `<div class="head"><div><div class="t">${esc(c.paper_id)}</div><div class="s">${esc(locText(c))}${c.section && c.section !== "Front matter" ? " · § " + esc(c.section) : ""}</div></div><button class="x" id="closeev" aria-label="Close the evidence">×</button></div><div class="body">${body}</div>`;
  $("#aside").scrollTop = 0;
  const first = document.querySelector("#aside .hl, #aside .ln.hit, #aside tr.hit");
  const go = () => first && first.scrollIntoView({block:"center"});
  const img = document.querySelector("#aside img");
  if (img && !img.complete) img.onload = go; else setTimeout(go, 260);  // after the column has opened
}

let CURRENT = null;
function show(v){
  CITES.length = 0; OBS.forEach(o => o.disconnect()); OBS = [];
  if (v !== CURRENT){ closeEvidence(); CURRENT = v; }
  renderNav(v);
  if (v === "summary") renderSummary(); else renderPaper(D.dossiers.find(d => d.paper_id === v));
  mountCharts();
  $("#main").scrollTop = 0; window.scrollTo(0, 0);
  if (decodeURIComponent(location.hash.slice(1)) !== v) history.replaceState(null, "", "#" + encodeURIComponent(v));
}

// one delegated handler for every clickable thing
document.addEventListener("click", ev => {
  const t = ev.target.closest("[data-i],[data-claim],[data-go],[data-v],#closeev");
  if (!t) return;
  if (t.id === "closeev") return closeEvidence();
  if (t.dataset.v) return show(t.dataset.v);
  if (t.dataset.go){ ev.preventDefault(); return show(t.dataset.go); }
  if (t.dataset.i !== undefined) return showEvidence(CITES[+t.dataset.i], t);
  if (t.dataset.claim){
    if (t.dataset.pid !== CURRENT) show(t.dataset.pid);
    const el = document.getElementById("claim-" + t.dataset.claim);
    if (el){ el.scrollIntoView({behavior:"smooth", block:"start"}); el.animate([{boxShadow:"0 0 0 3px rgba(240,71,26,.5)"},{boxShadow:"0 0 0 3px rgba(240,71,26,0)"}], {duration:1400}); }
  }
});
document.addEventListener("keydown", ev => { if (ev.key === "Escape") closeEvidence(); });

// tooltip
const tip = $("#tip");
document.addEventListener("mouseover", ev => {
  const t = ev.target.closest("[data-tipc],[data-tip]");
  if (!t){ tip.classList.remove("on"); return; }
  if (t.dataset.tipc !== undefined){
    const c = CITES[+t.dataset.tipc], q = c.quote || "";
    tip.innerHTML = `<div class="tt"><span class="sw" style="background:${KCOL[c._k]}"></span>${esc(locText(c))}</div>${esc(q.length > 180 ? q.slice(0, 177) + "…" : q)}`;
  } else tip.innerHTML = `<div class="tt">${esc(t.dataset.tip)}</div>${esc(t.dataset.tipb || "")}`;
  tip.classList.add("on");
});
document.addEventListener("mousemove", ev => {
  if (!tip.classList.contains("on")) return;
  const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8), y = ev.clientY + 16 + tip.offsetHeight > innerHeight ? ev.clientY - tip.offsetHeight - 10 : ev.clientY + 16;
  tip.style.left = x + "px"; tip.style.top = y + "px";
});

(function init(){
  $("#wordmark").innerHTML = dots("TRACEABLE REVIEW", 3, false);
  $("#coll").textContent = D.collection_name;
  const fromHash = () => { const h = decodeURIComponent(location.hash.slice(1)); return D.dossiers.some(d => d.paper_id === h) ? h : "summary"; };
  show(fromHash());
  window.addEventListener("hashchange", () => show(fromHash()));
})();
</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description="Build the offline HTML viewer for a finished run.")
    ap.add_argument("--out", required=True, help="the run's output folder (contains <paper_id>/dossier.json)")
    ap.add_argument("--collection", required=True, help="the collection folder that was reviewed")
    a = ap.parse_args()
    build_viewer(Path(a.out).resolve(), Path(a.collection).resolve())


if __name__ == "__main__":
    main()
