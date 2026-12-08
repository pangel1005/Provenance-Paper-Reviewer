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
   IDEA one instrument, many specimens: the page is a fixed mold, and switching paper re-sets its readouts, blocks and sections in place
   PICTURE isometric claim landscape (collection) that re-forms into each paper's evidence skyline; LED readouts that roll; sections that stretch
   COLOUR milk ground with a faint dot grid, near-black ink, cobalt for verified evidence, vermilion for contradicted or flagged, warm greys for unknown
   TYPE system display sans 600 for titles, system sans for text, mono for small captions, a built-in 5x7 dot matrix for readouts
   LAYOUT laptop: paper list left, finding and instrument across the top, readout strip, the chart full width, then the sections; phone: stacked */
:root{
  --bg:#f4f1ea; --surf:#fffdf9; --surf2:#faf7f1; --line:#e6e0d4; --line2:#d5ccbc; --ink:#151515; --ink2:#38352f; --muted:#69645a;
  --blue:#2a55e5; --blue-bg:#ebf0ff; --blue-line:#c2d0fb; --red:#f0471a; --red-bg:#fff0e9; --red-line:#ffc4b0;
  --grey:#c8c0b1; --grey-bg:#efebe3;
  --sans:"Segoe UI Variable Text","SF Pro Text",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --display:"Segoe UI Variable Display","SF Pro Display",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:ui-monospace,"Cascadia Mono","SFMono-Regular",Consolas,monospace;
  --ease:cubic-bezier(.22,.8,.24,1);
  --sh1:0 1px 2px rgba(60,45,20,.06);
  --sh2:0 1px 0 rgba(255,255,255,.9) inset,0 1px 2px rgba(60,45,20,.05),0 16px 36px -22px rgba(60,45,20,.32);
  --sh3:0 24px 54px -26px rgba(60,45,20,.42);
  color-scheme:light;
}
*{box-sizing:border-box;min-width:0}
html,body{margin:0;height:100%}
body{font:15px/1.55 var(--sans);color:var(--ink);background:var(--bg);overflow:hidden;-webkit-font-smoothing:antialiased}
a{color:var(--blue);text-decoration:none} a:hover{text-decoration:underline}
button{font:inherit;color:inherit}
code{font:13px var(--mono);background:var(--surf2);border:1px solid var(--line);border-radius:5px;padding:0 5px;overflow-wrap:anywhere}
::selection{background:#ffd9c9}
[hidden]{display:none !important}

/* top bar */
header{height:60px;display:flex;align-items:center;gap:16px;padding:0 20px;background:rgba(255,253,249,.92);border-bottom:1px solid var(--line);
  position:relative;z-index:6;box-shadow:0 10px 28px -22px rgba(60,45,20,.45)}
.mark{display:grid;grid-template-columns:repeat(3,6px);gap:2px;flex:none}
.mark i{width:6px;height:6px;border-radius:1.5px;background:var(--ink)}
.mark i.o{background:var(--red);animation:blink 2.4s steps(1) infinite} .mark i.e{background:transparent}
@keyframes blink{50%{background:var(--blue)}}
#wordmark{line-height:0;color:var(--ink);flex:0 1 auto;min-width:0}
svg.dots{max-width:100%;height:auto}
.dots .off{opacity:.07}
header .coll{color:var(--muted);font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-left:1px solid var(--line);padding-left:14px}
header .hint{margin-left:auto;color:var(--muted);font-size:13px;white-space:nowrap}
kbd{font:600 11.5px var(--mono);border:1px solid var(--line2);border-bottom-width:2px;border-radius:5px;padding:0 5px;background:var(--surf);color:var(--ink2)}

/* layout: the evidence column exists only while a source is open */
.app{display:grid;grid-template-columns:252px minmax(0,1fr) 0;height:calc(100% - 60px);transition:grid-template-columns .42s var(--ease)}
.app.ev{grid-template-columns:252px minmax(0,1fr) minmax(380px,42%)}
nav{overflow:auto;padding:16px 12px 30px;border-right:1px solid var(--line);background:var(--surf2);position:relative}
nav .sep{font:600 11.5px var(--mono);letter-spacing:.06em;text-transform:uppercase;color:var(--muted);padding:18px 10px 6px}
nav button{display:block;width:100%;text-align:left;border:0;background:none;padding:10px 11px;border-radius:12px;cursor:pointer;margin:2px 0;position:relative;z-index:1;transition:transform .2s var(--ease)}
nav button:hover{transform:translateX(2px)}
nav .ind{position:absolute;left:0;top:0;z-index:0;border-radius:12px;background:var(--surf);border:1px solid var(--line);
  box-shadow:0 1px 2px rgba(60,45,20,.06),0 10px 22px -16px rgba(60,45,20,.45);pointer-events:none;
  transition:transform .5s var(--ease),width .5s var(--ease),height .5s var(--ease)}
nav .ind::before{content:"";position:absolute;left:-1px;top:12px;bottom:12px;width:3px;border-radius:2px;background:var(--red)}
nav .pn{font-weight:600;font-size:14.5px;color:var(--ink)}
nav .ps{font-size:13px;color:var(--muted);margin-top:5px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
main{overflow:auto;container-type:inline-size;
  background:radial-gradient(circle at 1px 1px,rgba(90,70,40,.09) 1px,transparent 1.4px) 0 0/18px 18px,var(--bg)}
.wrap{max-width:1240px;margin:0 auto;padding:30px clamp(16px,3.2vw,40px) 80px}
aside{border-left:1px solid var(--line);background:var(--surf);overflow:auto;display:flex;flex-direction:column;box-shadow:-24px 0 50px -40px rgba(60,45,20,.5)}
.app:not(.ev) aside{visibility:hidden}

/* type */
h1{font:600 clamp(30px,3.6vw,44px)/1.07 var(--display);letter-spacing:-.022em;margin:0;color:var(--ink)}
h1 .soft{color:#a39c90;display:block}
.lede{font-size:17px;color:var(--ink2);margin:12px 0 0;max-width:62ch}
h2{font:600 23px/1.2 var(--display);letter-spacing:-.012em;margin:48px 0 6px;display:flex;align-items:center;flex-wrap:wrap}
h2 .ix{font:600 11.5px var(--mono);color:var(--muted);background:var(--surf);border:1px solid var(--line);border-radius:6px;padding:2px 7px;margin-right:12px;box-shadow:var(--sh1)}
h2 .cnt{font:600 13px var(--mono);color:var(--muted);margin-left:10px}
.sub{color:var(--muted);margin:0 0 14px;font-size:14.5px;max-width:80ch}
h3{font-size:15.5px;font-weight:650;margin:20px 0 8px;display:flex;align-items:center;gap:8px}
p{color:var(--ink2)}
.muted{color:var(--muted)} .small{font-size:13.5px}
.slot{display:flow-root}

/* hero: the finding on the left, the instrument on the right */
.hero{display:grid;grid-template-columns:minmax(0,1fr) clamp(300px,34%,430px);gap:28px;align-items:start}
@container (max-width:860px){.hero{grid-template-columns:1fr}}
.kicker{font:600 12.5px var(--mono);letter-spacing:.02em;color:var(--muted);margin-bottom:10px;overflow-wrap:anywhere}
#why{font-size:15.5px;color:var(--ink2);max-width:76ch;margin:14px 0 0}
#why:empty{display:none}
.instr{background:var(--surf);border:1px solid var(--line);border-radius:20px;padding:16px 18px 14px;box-shadow:var(--sh2)}
.cap{font:600 11px var(--mono);letter-spacing:.07em;text-transform:uppercase;color:var(--muted);display:flex;justify-content:space-between;gap:10px}
.win{background:linear-gradient(#f5f1e9,#fbf8f3);border-radius:12px;padding:12px 14px;margin-top:8px;
  box-shadow:inset 0 1px 3px rgba(60,45,20,.16),inset 0 0 0 1px rgba(60,45,20,.06),0 1px 0 rgba(255,255,255,.9)}
#decsub{font-size:13.5px;color:var(--muted);margin-top:8px}
.stepper{display:flex;align-items:center;gap:10px;margin-top:14px;padding-top:12px;border-top:1px dashed var(--line)}
.sbtn{width:38px;height:38px;flex:none;border-radius:12px;border:1px solid var(--line);background:var(--surf2);cursor:pointer;font-size:19px;line-height:1;
  box-shadow:var(--sh1);transition:transform .18s var(--ease),box-shadow .18s,border-color .18s}
.sbtn:hover:not(:disabled){transform:translateY(-2px);border-color:var(--line2);box-shadow:0 8px 16px -10px rgba(60,45,20,.5)}
.sbtn:active:not(:disabled){transform:translateY(1px)}
.sbtn:disabled{opacity:.35;cursor:default}
.pips{display:flex;gap:5px;flex:1;justify-content:center;align-items:center;flex-wrap:wrap}
.pips i{height:9px;width:9px;border-radius:3px;background:var(--line2);cursor:pointer;transition:width .45s var(--ease),background .3s,transform .2s}
.pips i:hover{transform:translateY(-2px)}
.pips i.r{background:#f3b7a2} .pips i.b{background:#b8c7f6}
.pips i.on{width:28px;background:var(--ink)}
#nextname{font-size:12.5px;color:var(--muted);text-align:center;margin-top:8px;min-height:1.3em}

/* LED readouts */
.led{display:inline-block;line-height:0;color:var(--ink);transition:color .5s}
.led svg{display:block;overflow:hidden;transition:width .45s var(--ease),height .45s var(--ease)}
.led rect{fill:currentColor;transition:opacity .28s}
.led rect.off{opacity:.07}
.led rect.gap{opacity:0}
.led.b{color:var(--blue)} .led.r{color:var(--red)} .led.g{color:#a39c90}
.ropanel{padding:16px 18px}
.ros{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px}
@container (max-width:900px){.ros{grid-template-columns:repeat(3,minmax(0,1fr))}}
@container (max-width:520px){.ros{grid-template-columns:repeat(2,minmax(0,1fr))}}
.ro .win{margin:0;padding:13px 12px;transition:box-shadow .3s}
.ro .l{font-size:13px;color:var(--muted);margin-top:8px}
.lrow{display:flex;align-items:center;gap:14px 18px;margin-top:16px;flex-wrap:wrap}
.lbar{flex:1 1 260px;display:flex;height:16px;border-radius:8px;background:var(--grey-bg);overflow:hidden;
  box-shadow:inset 0 1px 3px rgba(60,45,20,.16)}
.lbar i{flex:0 0 0;flex-grow:0;transition:flex-grow 1s var(--ease);
  box-shadow:inset -2px 0 0 var(--surf),inset 0 3px 0 rgba(255,255,255,.22),inset 0 -3px 0 rgba(0,0,0,.12)}
.lbar .sv{background:var(--blue)} .lbar .sx{background:var(--red)} .lbar .sc{background:var(--grey)}
.lkey{display:flex;gap:6px 16px;font-size:13.5px;color:var(--ink2);flex-wrap:wrap}
.lkey b{font:650 13.5px var(--mono);color:var(--ink)}

/* panels and charts */
.panel{background:var(--surf);border:1px solid var(--line);border-radius:20px;padding:22px 24px;margin:22px 0;box-shadow:var(--sh2)}
.panel .ph{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
.panel .ph h2{margin:0}
.panel .ph .sub{margin:0;font-size:14px}
.chartrow{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:26px;align-items:start;margin-top:10px}
@container (max-width:900px){.chartrow{grid-template-columns:1fr}}
.chart{position:relative;min-height:140px}
.chartmsg{position:absolute;inset:0;display:grid;place-items:center;text-align:center;padding:24px;color:var(--muted);opacity:0;transition:opacity .4s;pointer-events:none}
.chartmsg.on{opacity:1}
svg.iso{display:block;overflow:visible}
svg.iso .tile{fill:#e7e1d6;stroke:#f6f2ea;stroke-width:1}
svg.iso .shadows polygon{fill:rgba(70,50,20,.2)}
svg.iso g.bar{transition:transform .22s var(--ease)}
svg.iso g.bar polygon.top{stroke:rgba(255,255,255,.4);stroke-width:.8}
svg.iso g.bar.c{cursor:pointer}
svg.iso g.bar.c:hover{transform:translateY(-7px)}
svg.iso g.bar.c:hover polygon{filter:brightness(1.12) saturate(1.1)}
svg.iso text{font:13px var(--sans);fill:var(--ink2);paint-order:stroke;stroke:var(--surf);stroke-width:4px}
svg.iso text.cl{fill:var(--muted);font-size:12.5px}
svg.iso .labset{transition:opacity .45s}
.notes{display:grid;gap:16px;font-size:14px}
.note .k{font-size:13px;color:var(--muted)}
.note .t{color:var(--ink2)}
.note .t.big{font:650 26px/1.1 var(--display);color:var(--blue)}
.keyrow{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13.5px;color:var(--ink2);align-items:center}
.sw{display:inline-block;width:12px;height:12px;border-radius:3px;vertical-align:-1px;margin-right:6px;box-shadow:inset 0 -2px 0 rgba(0,0,0,.18)}
.clist{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:6px}
.clist button{width:100%;text-align:left;border:1px solid var(--red-line);background:var(--red-bg);border-radius:10px;padding:7px 10px;cursor:pointer;font-size:13.5px;color:var(--ink2);
  transition:transform .18s var(--ease),box-shadow .18s,border-color .18s}
.clist button b{color:var(--red);font-weight:650}
.clist button:hover{border-color:var(--red);transform:translateX(3px);box-shadow:0 8px 16px -12px rgba(240,71,26,.6)}
.flatwrap{overflow-x:auto;margin-top:18px;padding-top:14px;border-top:1px dashed var(--line)}
.flatwrap:empty{display:none}
.flat{display:grid;gap:3px;align-items:center;width:max-content}
.flat .fl{font-size:13px;color:var(--muted);padding-right:10px;white-space:nowrap}
.flat .sq{width:14px;height:14px;border-radius:3px;background:#e6e0d5}
.flat .sq.c{cursor:pointer;box-shadow:inset 0 -2px 0 rgba(0,0,0,.16);transition:transform .15s}
.flat .sq.c:hover{transform:translateY(-2px);outline:2px solid var(--ink);outline-offset:1px}

/* paper cards */
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}
.pcard{background:var(--surf);border:1px solid var(--line);border-radius:16px;padding:16px;cursor:pointer;text-align:left;display:flex;flex-direction:column;gap:10px;
  box-shadow:var(--sh1);transition:transform .22s var(--ease),box-shadow .22s,border-color .22s}
.pcard:hover{transform:translateY(-4px);border-color:var(--line2);box-shadow:var(--sh3)}
.pcard .pn{font-weight:650;font-size:15.5px;line-height:1.25}
.pcard .pid{font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px}
.pcard .st{display:flex;justify-content:space-between;font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:9px;margin-top:auto}
.pcard .st b{color:var(--ink);font-variant-numeric:tabular-nums}
.dec{font-weight:650;font-size:13.5px}
.dec.r{color:var(--red)} .dec.b{color:var(--blue)}
.sqs{display:flex;gap:3px;flex-wrap:wrap}
.sqs i{width:14px;height:14px;border-radius:3px;box-shadow:inset 0 -2px 0 rgba(0,0,0,.18);cursor:pointer;transition:transform .15s}
.sqs i:hover{transform:translateY(-2px)}

/* honeycomb */
.bands{overflow-x:auto}
.band{display:grid;grid-template-columns:150px minmax(0,1fr);align-items:center;gap:16px;padding:9px 0;border-bottom:1px solid var(--line)}
.band:last-child{border-bottom:0}
.band .bl{font-weight:600;font-size:14px;cursor:pointer}
.band .bl:hover{color:var(--blue)}
.band .bl small{display:block;font-weight:400;color:var(--muted);font-size:13px}
svg.hex polygon.c{cursor:pointer;transition:transform .15s;transform-box:fill-box;transform-origin:center}
svg.hex polygon.c:hover{filter:brightness(1.15);transform:scale(1.18)}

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
.pill.go{cursor:pointer;background:var(--surf);transition:color .15s,border-color .15s}.pill.go:hover{color:var(--blue);border-color:var(--blue)}

/* dossier sections */
.card{background:var(--surf);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin:10px 0;box-shadow:0 1px 2px rgba(60,45,20,.05),0 10px 24px -22px rgba(60,45,20,.4)}
.claim{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:22px;position:relative;overflow:hidden}
.claim::before{content:"";position:absolute;left:0;top:0;bottom:0;width:4px;background:var(--lc,var(--grey))}
@container (max-width:860px){.claim{grid-template-columns:1fr}}
.claim .hd{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.claim .id{font:700 14px var(--mono)}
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
.cite{display:block;width:100%;text-align:left;border:1px solid var(--line);background:var(--surf2);border-radius:10px;padding:7px 11px;margin:6px 0;cursor:pointer;
  transition:border-color .15s,background .15s,transform .18s var(--ease),box-shadow .18s}
.cite:hover{border-color:var(--blue-line);background:#f6f8ff;transform:translateY(-1px);box-shadow:0 8px 18px -14px rgba(42,85,229,.6)}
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
#alerts .card{margin:14px 0 0}

/* evidence */
aside .head{position:sticky;top:0;background:rgba(255,253,249,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);padding:14px 18px;z-index:2;display:flex;gap:12px;align-items:flex-start}
aside .head .t{font-weight:650}
aside .head .s{font-size:13px;color:var(--blue);margin-top:2px;overflow-wrap:anywhere}
aside .x{margin-left:auto;border:1px solid var(--line);background:var(--surf2);border-radius:10px;width:34px;height:34px;cursor:pointer;font-size:18px;line-height:1;flex:none;transition:transform .18s var(--ease),border-color .15s}
aside .x:hover{border-color:var(--ink);transform:rotate(90deg)}
aside .body{padding:16px 18px}
.quotebox{border:1px solid var(--red-line);border-left:3px solid var(--red);background:var(--red-bg);padding:10px 12px;margin:0 0 14px;font-size:14.5px;border-radius:4px 10px 10px 4px}
.pagewrap{position:relative;width:100%;border:1px solid var(--line2);border-radius:10px;overflow:hidden;background:#fff;box-shadow:0 18px 40px -24px rgba(60,45,20,.5)}
.pagewrap img{display:block;width:100%;height:auto}
.hl{position:absolute;background:rgba(240,71,26,.26);mix-blend-mode:multiply;border-radius:2px;outline:1.5px solid rgba(240,71,26,.85);animation:hlpulse 1.3s var(--ease) .45s 2}
@keyframes hlpulse{0%{box-shadow:0 0 0 0 rgba(240,71,26,.55)}100%{box-shadow:0 0 0 16px rgba(240,71,26,0)}}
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
  padding:10px 12px;font-size:13.5px;color:var(--ink2);box-shadow:0 18px 38px -16px rgba(40,30,10,.4);opacity:0;transform:translateY(4px) scale(.98);
  transition:opacity .12s,transform .16s var(--ease)}
#tip.on{opacity:1;transform:none}
#tip .tt{font-weight:650;color:var(--ink);margin-bottom:3px;display:flex;align-items:center;gap:6px}

@media (max-width:1000px){
  body{overflow:auto}
  .app{display:block;height:auto}
  nav{border-right:0;border-bottom:1px solid var(--line);display:flex;gap:6px;overflow-x:auto;padding:10px}
  nav .sep{display:none} nav button{flex:none;width:auto;max-width:240px}
  nav .ind::before{left:12px;right:12px;top:auto;bottom:-1px;width:auto;height:3px}
  main{overflow:visible}
  aside{position:fixed;inset:0 0 0 auto;width:min(560px,94vw);z-index:20;box-shadow:-20px 0 40px rgba(40,30,10,.25)}
  .app:not(.ev) aside{display:none}
  header .hint{display:none}
  header .coll{min-width:0}
}
@media (max-width:560px){header .coll{display:none}}
@media (prefers-reduced-motion:reduce){*,*::before{transition:none !important;animation:none !important}}
</style>
</head>
<body>
<header>
  <div class="mark" aria-hidden="true"><i></i><i class="e"></i><i class="o"></i><i class="e"></i><i></i><i class="e"></i><i></i><i class="e"></i><i></i></div>
  <span id="wordmark"></span>
  <span class="coll" id="coll"></span>
  <span class="hint"><kbd>←</kbd> <kbd>→</kbd> switch paper · click any block, hexagon or quote to open its source</span>
</header>
<div class="app" id="app">
  <nav id="nav"><div class="ind" id="navind"></div></nav>
  <main id="main"><div class="wrap">
    <section class="hero">
      <div>
        <div class="kicker" id="kicker"></div>
        <h1 id="title"></h1>
        <p class="lede" id="lede"></p>
        <p id="why"></p>
        <div class="slot" id="alerts"></div>
      </div>
      <div class="instr">
        <div class="cap"><span>Recommendation</span><span id="pos"></span></div>
        <div class="win"><span class="led" id="dec" data-cell="7" data-wrap="1"></span></div>
        <div id="decsub"></div>
        <div class="stepper">
          <button class="sbtn" data-step="-1" id="prev" aria-label="Previous">‹</button>
          <div class="pips" id="pips"></div>
          <button class="sbtn" data-step="1" id="next" aria-label="Next">›</button>
        </div>
        <div id="nextname"></div>
      </div>
    </section>
    <section class="panel ropanel" id="ropanel">
      <div class="ros" id="ros"></div>
      <div class="lrow">
        <div class="lbar" aria-hidden="true"><i class="sv"></i><i class="sx"></i><i class="sc"></i></div>
        <div class="lkey">
          <span><span class="sw" style="background:var(--blue)"></span>Verified <b id="nV">0</b></span>
          <span><span class="sw" style="background:var(--red)"></span>Contradicted <b id="nX">0</b></span>
          <span><span class="sw" style="background:var(--grey)"></span>Cannot be assessed <b id="nC">0</b></span>
        </div>
      </div>
    </section>
    <section class="panel" id="stage">
      <div class="ph"><h2 id="stageT"></h2><span class="sub" id="stageS"></span></div>
      <div class="chartrow"><div class="chart" id="chart"><div class="chartmsg" id="chartmsg"></div></div><div class="notes slot" id="notes"></div></div>
      <div class="flatwrap slot" id="flat"></div>
    </section>
    <div class="slot" id="body">
      <div id="bodySum" hidden></div>
      <div id="bodyPaper" hidden>
        <h2><span class="ix">01</span>Summary</h2>
        <div class="slot" data-slot="summary"></div>
        <h2><span class="ix">02</span>Main claims and evidence check<span class="cnt" id="cntClaims"></span></h2>
        <div class="sub">Each claim with the passage that states it, and the assessment with the evidence behind its label.</div>
        <div class="slot" data-slot="claims"></div>
        <h2><span class="ix">03</span>Data and code check<span class="cnt" id="cntData"></span></h2>
        <div class="sub">Analyses re-run in Python from the supplied files; every script and its output is saved and citable.</div>
        <div class="slot" data-slot="data"></div>
        <h2><span class="ix">04</span>Reporting gaps<span class="cnt" id="cntGaps"></span></h2>
        <div class="sub">Problems documented in the paper, most serious first, then information that is missing.</div>
        <div class="slot" data-slot="gaps"></div>
        <h2><span class="ix">05</span>Questions for the authors<span class="cnt" id="cntQ"></span></h2>
        <div class="slot" data-slot="questions"></div>
        <h2><span class="ix">06</span>Recommendation</h2>
        <div class="slot" data-slot="rec"></div>
        <div class="slot" data-slot="foot"></div>
      </div>
    </div>
  </div></main>
  <aside id="aside"></aside>
</div>
<div id="tip"></div>
<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CITES = [];  // append-only: index -> citation object, so markup built earlier stays valid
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
const attrStr = o => Object.entries(o || {}).map(([k, v]) => `${k}="${esc(v)}"`).join(" ");

// ---- motion helpers
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const EASE = t => t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
const OUT = t => 1 - Math.pow(1 - t, 3);
const EASE_CSS = "cubic-bezier(.22,.8,.24,1)";
const NS = "http://www.w3.org/2000/svg";
function sv(tag, attrs, parent){ const e = document.createElementNS(NS, tag); for (const k in (attrs || {})) e.setAttribute(k, attrs[k]); if (parent) parent.appendChild(e); return e; }
const rgb = hex => { const n = parseInt(String(hex).slice(1), 16); return [n >> 16, (n >> 8) & 255, n & 255]; };
const shade = (c, f) => `rgb(${c.map(x => Math.round(f < 0 ? x * (1 + f) : x + (255 - x) * f)).join(",")})`;
const mix = (hex, f) => shade(rgb(hex), f);
const pts = a => a.map(p => p[0].toFixed(1) + "," + p[1].toFixed(1)).join(" ");

// a text block whose content is replaced in place: it fades and settles, nothing else moves abruptly
function swapText(el, html, delay = 0){
  if (el._h === html) return; el._h = html; el.innerHTML = html;
  if (!REDUCED)  // no visibility check: reading layout here would force one layout per text
    el.animate([{opacity: 0, transform: "translateY(8px)", filter: "blur(4px)"}, {opacity: 1, transform: "none", filter: "blur(0)"}],
               {duration: 480, delay, easing: EASE_CSS, fill: "backwards"});
}
// sections of the mold: new content is poured in and each section stretches or shrinks to it.
// All sections are measured together (read all, write all, read all) so a switch costs two layouts, not two per section.
function fillAll(list){
  list = list.filter(([el, html]) => el && el._h !== html);
  const live = list.map(([el]) => !REDUCED && el.offsetParent !== null);
  const h0 = list.map(([el], i) => live[i] ? el.getBoundingClientRect().height : 0);
  // cancel only the animations this code started: getAnimations() would force a style pass per section
  for (const [el, html] of list){ (el._anims || []).forEach(a => a.cancel()); el._anims = []; el._h = html; el.innerHTML = html; }
  const h1 = list.map(([el], i) => live[i] ? el.getBoundingClientRect().height : 0);
  list.forEach(([el, , delay = 0], i) => {
    if (!live[i]) return;
    if (Math.abs(h1[i] - h0[i]) > 1){
      el.style.overflow = "hidden";
      const a = el.animate([{height: h0[i] + "px"}, {height: h1[i] + "px"}], {duration: Math.min(950, 440 + Math.abs(h1[i] - h0[i]) * .18), easing: EASE_CSS});
      a.onfinish = a.oncancel = () => { el.style.overflow = ""; };
      el._anims.push(a);
    }
    el._anims.push(el.animate([{opacity: 0, transform: "translateY(10px)"}, {opacity: 1, transform: "none"}], {duration: 440, delay, easing: EASE_CSS, fill: "backwards"}));
  });
}
// FLIP: sections below a change glide to their new place instead of jumping
const flipFirst = els => els.map(e => [e, e.getBoundingClientRect().top]);
function flipPlay(first){
  if (REDUCED) return;
  for (const [e, y0] of first){ const dy = y0 - e.getBoundingClientRect().top;
    if (Math.abs(dy) > 2) e.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], {duration: 600, easing: EASE_CSS}); }
}
function tnum(el, to){
  const from = +(el.dataset.n || 0); el.dataset.n = to; cancelAnimationFrame(el._raf);
  if (REDUCED || from === to){ el.textContent = to; return; }
  const t0 = performance.now(), step = now => { const p = Math.min(1, (now - t0) / 800);
    el.textContent = Math.round(from + (to - from) * OUT(p)); if (p < 1) el._raf = requestAnimationFrame(step); };
  el._raf = requestAnimationFrame(step);
}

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
// LED display: the same dots are kept and switched on or off, so a new value sweeps across the old one.
// With data-wrap, a phrase that would need small dots on one line is set on two lines with bigger dots.
function ledCols(s){
  const cols = [];
  [...s.toUpperCase()].forEach((ch, i) => { const g = FONT[ch] || FONT[" "]; if (i) cols.push(null);
    for (let c = 0; c < 5; c++){ const col = []; for (let r = 0; r < 7; r++) col.push(g[r][c] === "1"); cols.push(col); } });
  return cols;
}
function led(el, str, wipe){
  str = String(str ?? "");
  const max = +(el.dataset.cell || 5), box = el.parentElement;
  if (el._avail == null)  // the window around a display does not change with its text: measure it once, again only on resize
    el._avail = box && box.clientWidth ? box.clientWidth - parseFloat(getComputedStyle(box).paddingLeft) * 2 : 0;
  const avail = el._avail;
  let lines = [str], n = Math.max(1, str.length * 6 - 1), cell = avail ? Math.min(max, (avail + 1) / n) : max;
  if (el.dataset.wrap && avail && cell < max && str.trim().includes(" ")){
    const w = str.trim().split(/\s+/); let best = null;
    for (let i = 1; i < w.length; i++){ const two = [w.slice(0, i).join(" "), w.slice(i).join(" ")], m = Math.max(...two.map(x => x.length)) * 6 - 1;
      if (!best || m < best.m) best = {two, m}; }
    const c2 = Math.min(max, (avail + 1) / best.m);
    if (c2 > cell * 1.25){ lines = best.two; n = best.m; cell = c2; }
  }
  cell = Math.max(2, Math.floor(cell * 4) / 4);
  const bits = lines.map(ledCols), R = lines.length * 8 - 1;
  if (el._cell !== cell){ el.textContent = ""; el._svg = sv("svg", {"aria-hidden": "true"}, el); el._grid = new Map(); el._cell = cell; el._n = 0; el._R = 0; }
  const svg = el._svg, d = cell - Math.max(.8, cell * .18), rx = cell > 3.5 ? 1.2 : .6;
  for (let c = 0; c < Math.max(n, el._n); c++) for (let r = 0; r < Math.max(R, el._R); r++){
    const k = c + "," + r; let rect = el._grid.get(k);
    if (!rect){ rect = sv("rect", {x: (c * cell).toFixed(2), y: (r * cell).toFixed(2), width: d.toFixed(2), height: d.toFixed(2), rx, class: "gap"}, svg); el._grid.set(k, rect); }
    const li = Math.floor(r / 8), rr = r % 8, col = li < bits.length && rr < 7 ? bits[li][c] : undefined;
    const cls = !col ? "gap" : col[rr] ? "on" : "off";
    if (rect._c !== cls){ rect._c = cls; rect.style.transitionDelay = wipe ? (c * 7 + li * 60) + "ms" : "0ms"; rect.setAttribute("class", cls); }
  }
  el._n = Math.max(n, el._n); el._R = Math.max(R, el._R);
  svg.style.width = (n * cell - (cell - d)).toFixed(2) + "px"; svg.style.height = (R * cell - (cell - d)).toFixed(2) + "px";
  el._str = str; el.setAttribute("role", "img"); el.setAttribute("aria-label", str);
}
// a number on an LED display rolls from its old value to the new one
function roll(el, to, fmt){
  cancelAnimationFrame(el._raf);
  if (to == null){ el._num = null; led(el, "-", true); return; }
  const from = el._num && el._num.length === to.length ? el._num : to.map(() => 0);
  el._num = to;
  if (REDUCED || from.every((v, i) => v === to[i])){ led(el, fmt(to), false); return; }
  const t0 = performance.now(), step = now => { const p = Math.min(1, (now - t0) / 950), e = OUT(p);
    led(el, fmt(p < 1 ? from.map((v, i) => v + (to[i] - v) * e) : to), false);
    if (p < 1) el._raf = requestAnimationFrame(step); };
  el._raf = requestAnimationFrame(step);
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

// ---- isometric blocks (GitHub-style skyline); rows run down-left, columns down-right.
// One chart for the whole page: a new data set does not redraw it, every block grows, shrinks, recolours or moves to its new place.
const FLOOR = "#e7e1d6";
class Iso {
  constructor(host){
    this.host = host; this.W = Math.floor(host.clientWidth) || 800;
    this.svg = sv("svg", {class: "iso", role: "img"}, host);
    const f = sv("filter", {id: "soft", x: "-30%", y: "-30%", width: "160%", height: "160%"}, sv("defs", {}, this.svg));
    sv("feGaussianBlur", {stdDeviation: "1.8"}, f);
    this.gFloor = sv("g", {}, this.svg);
    this.gShadow = sv("g", {class: "shadows", filter: "url(#soft)"}, this.svg);
    this.gBars = sv("g", {}, this.svg);
    this.gLab = sv("g", {}, this.svg);
    this.cells = new Map(); this.lab = null; this.sig = null; this.raf = 0;
    this.L = {cols: 1, rows: 1, maxTw: 64, maxH: 180, top: 0}; this.Lf = this.L; this.Lt = this.L;
    this.tick = this.tick.bind(this);
    new ResizeObserver(() => { const W = Math.floor(host.clientWidth); if (W && W !== this.W){ this.W = W; if (!this.raf) this.draw(); } }).observe(host);
  }
  make(){
    const s = {tile: sv("polygon", {class: "tile"}, this.gFloor), sh: sv("polygon", {}, this.gShadow), g: sv("g", {class: "bar"}, this.gBars)};
    s.fl = sv("polygon", {}, s.g); s.fr = sv("polygon", {}, s.g); s.ft = sv("polygon", {class: "top"}, s.g);
    return s;
  }
  static clearData(g){ for (const a of [...g.attributes]) if (a.name.startsWith("data-")) g.removeAttribute(a.name); g.classList.remove("c"); }
  set(spec){
    const cells = spec.cells || [], maxV = Math.max(1, ...cells.map(c => c.v || 0));
    for (const s of this.cells.values()){ s.f = s.cur; s.gone = true; }
    for (const c of cells){
      const k = c.r + "|" + c.c, to = {c: c.c, r: c.r, h: c.v ? Math.max(.035, c.v / maxV) : c.color ? .014 : 0,
        op: c.v || c.color ? 1 : 0, tile: 1, col: rgb(c.color || FLOOR)};
      let s = this.cells.get(k);
      if (!s){ s = this.make(); s.cur = {...to, h: 0, op: 0, tile: 0}; s.f = s.cur; this.cells.set(k, s); }
      s.t = to; s.gone = false;
      Iso.clearData(s.g);
      for (const [a, v] of Object.entries(c.attrs || {})) s.g.setAttribute(a, v);
      if (c.attrs) s.g.classList.add("c");
    }
    for (const s of this.cells.values()) if (s.gone){ s.t = {...s.cur, h: 0, op: 0, tile: 0}; Iso.clearData(s.g); }
    [...this.cells.values()].sort((a, b) => (a.t.c + a.t.r) - (b.t.c + b.t.r) || a.t.r - b.t.r).forEach(s => this.gBars.appendChild(s.g));
    this.Lf = this.L;
    this.Lt = {cols: Math.max(1, spec.cols || 0), rows: Math.max(1, (spec.rows || []).length), maxTw: spec.maxTw || 64, maxH: spec.maxH || 180,
               top: Math.max(0, ...cells.map(c => c.v ? Math.max(.035, c.v / maxV) : 0))};
    this.svg.setAttribute("aria-label", spec.aria || "");
    const sig = JSON.stringify([spec.rows, spec.colLabels]);
    if (sig !== this.sig){
      this.sig = sig;
      if (this.lab){ const old = this.lab.g; old.style.opacity = 0; setTimeout(() => old.remove(), 500); }
      const g = sv("g", {class: "labset"}, this.gLab); g.style.opacity = 0;
      const rowsT = (spec.rows || []).map((t, r) => { const e = sv("text", {}, g); e.textContent = t; return {e, r}; });
      const colsT = (spec.colLabels || []).map((t, c) => { if (!t) return null; const e = sv("text", {class: "cl", "text-anchor": "middle"}, g); e.textContent = t; return {e, c}; }).filter(Boolean);
      this.lab = {g, rowsT, colsT};
      setTimeout(() => { g.style.opacity = 1; }, REDUCED ? 0 : 260);
    }
    this.t0 = performance.now(); this.dur = REDUCED ? 0 : 860; this.spread = REDUCED ? 0 : 340;
    if (!this.raf) this.raf = requestAnimationFrame(this.tick);
  }
  tick(now){
    const el = now - this.t0, span = Math.max(1, this.Lt.cols + this.Lt.rows);
    const lp = this.dur ? EASE(Math.min(1, el / (this.dur + this.spread * .5))) : 1, L = {};
    for (const k in this.Lt) L[k] = this.Lf[k] + (this.Lt[k] - this.Lf[k]) * lp;
    this.L = L;
    for (const s of this.cells.values()){
      const delay = this.spread * ((s.t.c + s.t.r) / span);
      const p = this.dur ? EASE(Math.min(1, Math.max(0, (el - delay) / this.dur))) : 1, f = s.f, t = s.t;
      s.cur = {c: f.c + (t.c - f.c) * p, r: f.r + (t.r - f.r) * p, h: f.h + (t.h - f.h) * p, op: f.op + (t.op - f.op) * p,
               tile: f.tile + (t.tile - f.tile) * p, col: f.col.map((v, i) => v + (t.col[i] - v) * p)};
    }
    this.draw();
    if (el < this.dur + this.spread) this.raf = requestAnimationFrame(this.tick);
    else {
      this.raf = 0;
      for (const [k, s] of this.cells) if (s.gone){ s.tile.remove(); s.sh.remove(); s.g.remove(); this.cells.delete(k); }
    }
  }
  draw(){
    const L = this.L, W = this.W, pad = 12, rows = L.rows, cols = L.cols;
    const labelW = Math.min(170, Math.max(80, W * .17));
    const tw = Math.max(14, Math.min(L.maxTw, (W - labelW - 2 * pad) / ((cols + rows) / 2)));
    const th = tw / 2, hw = tw / 2 * .86, hh = th / 2 * .86;
    const maxH = Math.max(70, Math.min(L.maxH, W * .3));
    const top = Math.max(20, L.top * maxH) + 8;
    const gridW = (cols + rows) * tw / 2 + labelW;
    const ox = pad + rows * tw / 2 + Math.max(0, (W - 2 * pad - gridW) / 2), oy = top + pad;
    const H = Math.ceil(oy + (cols + rows) * th / 2 + 30);
    this.svg.setAttribute("width", W); this.svg.setAttribute("height", H); this.svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    for (const s of this.cells.values()){
      const q = s.cur, x = ox + (q.c - q.r) * tw / 2, y = oy + (q.c + q.r) * th / 2 + th / 2, h = q.h * maxH, cy = y - h;
      const col = q.col.map(Math.round);
      s.tile.setAttribute("points", pts([[x, y - hh], [x + hw, y], [x, y + hh], [x - hw, y]]));
      s.tile.style.opacity = q.tile;
      const a = h * .45;  // light from the upper left: the shadow falls along the rows, down to the right
      s.sh.setAttribute("points", pts([[x, y - hh], [x + hw + a, y + a / 2], [x + a, y + hh + a / 2], [x - hw, y]]));
      s.sh.style.opacity = q.op * Math.min(1, h / 24);
      s.fl.setAttribute("points", pts([[x - hw, cy], [x, cy + hh], [x, y + hh], [x - hw, y]])); s.fl.setAttribute("fill", shade(col, -.12));
      s.fr.setAttribute("points", pts([[x, cy + hh], [x + hw, cy], [x + hw, y], [x, y + hh]])); s.fr.setAttribute("fill", shade(col, -.28));
      s.ft.setAttribute("points", pts([[x, cy - hh], [x + hw, cy], [x, cy + hh], [x - hw, cy]])); s.ft.setAttribute("fill", `rgb(${col})`);
      s.g.style.opacity = q.op;
    }
    if (this.lab){
      const gap = Math.max(th / 2, 15);  // keep row names apart when the chart is small
      for (const {e, r} of this.lab.rowsT){ e.setAttribute("x", (ox + (cols - .15 - r) * tw / 2).toFixed(1)); e.setAttribute("y", (oy + (cols - .15) * th / 2 + r * gap + th / 2 + 5).toFixed(1)); }
      for (const {e, c} of this.lab.colsT){ e.setAttribute("x", (ox + (c - rows + 1) * tw / 2 - hw * .55).toFixed(1)); e.setAttribute("y", (oy + (c + rows - 1) * th / 2 + th / 2 + hh + 15).toFixed(1)); }
    }
  }
}
function flatGrid(o){
  if (!o.cols || !o.rows.length) return "";
  let h = `<div class="flat" style="grid-template-columns:auto repeat(${o.cols},14px)">`;
  [...o.rows.keys()].reverse().forEach(r => {  // front row of the 3D chart on top, as it is read
    h += `<div class="fl">${esc(o.rows[r])}</div>`;
    for (let c = 0; c < o.cols; c++){
      const cell = o.cells.find(x => x.r === r && x.c === c);
      h += cell && cell.v ? `<span class="sq c" style="background:${cell.color}" ${attrStr(cell.attrs)}></span>` :
           cell && cell.color ? `<span class="sq" style="background:${cell.color};opacity:.55" ${attrStr(cell.attrs)}></span>` : `<span class="sq"></span>`;
    }
  });
  return h + `</div>`;
}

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

// ---- the two data sets the mold shows: the collection and one paper
const ORDER = ["summary", ...D.dossiers.map(d => d.paper_id)];
const RUN = (D.run || {}).run || (D.collection || {}).run || {};
const usd = a => "$" + a[0].toFixed(2), int = a => String(Math.round(a[0])), frac = a => Math.round(a[0]) + "/" + Math.round(a[1]);
const READOUTS = [["q", "verified quotes", int], ["x", "claims contradicted", int], ["p", "reproductions matched", frac], ["s", "seconds", int], ["c", "estimated cost", usd]];

function landscape(){
  const cells = [], contra = []; let cols = 0, best = null;
  D.dossiers.forEach((d, r) => {
    const ev = evMap(d); cols = Math.max(cols, (d.claims || []).length);
    const n = (d.run || {}).citations_verified || 0; if (!best || n > best.n) best = {d, n};
    (d.claims || []).forEach((cl, c) => {
      const l = label(ev[cl.id]) || "Cannot be assessed", q = claimQuotes(d, cl.id).length;
      if (l === "Contradicted") contra.push({d, cl});
      cells.push({r, c, v: q, color: lcol(l), attrs: {"data-claim": cl.id, "data-pid": d.paper_id,
        "data-tip": `${short(d)} · ${cl.id} · ${l} · ${plural(q, "quote")}`, "data-tipb": cl.statement || ""}});
    });
  });
  D.dossiers.forEach((d, r) => { for (let c = (d.claims || []).length; c < cols; c++) cells.push({r, c, v: 0}); });
  const spec = {rows: D.dossiers.map(short), cols, cells, colLabels: [...Array(cols).keys()].map(i => "C" + (i + 1)), maxTw: 96, maxH: 230,
                aria: "Claim landscape: one block per claim, height is the number of verified quotes, colour is the label"};
  const notes = `<div class="keyrow">${Object.entries(LCOL).map(([l, c]) => `<span><span class="sw" style="background:${c}"></span>${l}</span>`).join("")}</div>` +
    (best ? `<div class="note"><div class="k">Most evidence</div><div class="t"><b>${esc(short(best.d))}</b>, ${best.n} verified quotes</div></div>` : "") +
    `<div class="note"><div class="k">Contradicted claims</div>${contra.length ? `<ul class="clist">` + contra.map(x =>
        `<li><button data-claim="${esc(x.cl.id)}" data-pid="${esc(x.d.paper_id)}"><b>${esc(short(x.d))} ${esc(x.cl.id)}</b> ${esc((x.cl.statement || "").slice(0, 90))}${(x.cl.statement || "").length > 90 ? "…" : ""}</button></li>`).join("") + `</ul>`
        : `<div class="t">None</div>`}</div>`;
  return {spec, notes, cols};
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
      cells.push({r, c, v, color: v ? (fl ? RO : RB)[lv(v)] : null,
        attrs: v ? {"data-i": CITES.push(g.cs[0]) - 1, "data-tip": `${ROWN[k]}, ${g.lab} · ${plural(v, "quote")}${fl ? " · flagged" : ""}`,
                    "data-tipb": (g.cs[0].quote || "").slice(0, 170)} : null});
    });
    cols = Math.max(cols, groups[k].size);
  });
  kinds.forEach((k, r) => { for (let c = groups[k].size; c < cols; c++) cells.push({r, c, v: 0}); });
  const colLabels = [...Array(cols).keys()].map(c => groups.paper.size && c < groups.paper.size && (c === 0 || (c + 1) % (cols > 16 ? 5 : 2) === 0) ? String(c + 1) : "");
  return {spec: {rows: kinds.map(k => ROWN[k]), cols, cells, colLabels, maxTw: 84, maxH: 200,
                 aria: "Evidence skyline: one block per page, sheet or script, height is the number of verified quotes"},
          stats, total: cs.length, RB, RO};
}

function summaryModel(){
  const S = (D.collection || {}).summary || {}, n = D.dossiers.length;
  const tot = {V:0, X:0, C:0, T:0, cit:0, rej:0, nv:0, nf:0}, decs = {};
  for (const d of D.dossiers){
    const c = counts(d), dcc = (d.review || {}).data_code_check || {}, dec = ((d.review || {}).recommendation || {}).decision || "-";
    for (const k of ["V","X","C","T"]) tot[k] += c[k];
    tot.cit += (d.run||{}).citations_verified || 0; tot.rej += (d.run||{}).citations_rejected || 0;
    tot.nv += (dcc.verified || []).length; tot.nf += (dcc.failed || []).length;
    decs[dec] = (decs[dec] || 0) + 1;
  }
  const fresh = RUN.seconds && !(RUN.reused_dossiers || []).length;
  const top = Object.entries(decs).sort((a, b) => b[1] - a[1])[0] || ["-", 0];
  const others = Object.entries(decs).filter(e => e[0] !== top[0]).map(([k, m]) => `${m} ${k.toLowerCase()}`).join(", ");
  const L = landscape();
  return {
    kicker: `Collection · ${esc(D.collection_name)}`,
    title: `${tot.X ? `${tot.X} of ${tot.T} claims contradicted` : tot.T ? "No claim contradicted" : "No claims assessed"}<span class="soft">across ${plural(n, "paper")}</span>`,
    lede: `${tot.cit} quotes checked word for word against the source files, ${tot.rej ? `${tot.rej} rejected` : "none rejected"}. ` +
          `${tot.V} claims verified and ${tot.C} that the supplied material cannot settle.${fresh ? ` Reviewed in ${Math.round(RUN.seconds)} s for about $${Number(RUN.cost_usd || 0).toFixed(2)}.` : ""}`,
    why: "", alerts: "",
    decision: top[0], decsub: `Recommendation for ${top[1]} of ${plural(n, "paper")}${others ? "; " + esc(others) : ""}`,
    ro: {q: [tot.cit], x: [tot.X], p: tot.nv + tot.nf ? [tot.nv, tot.nv + tot.nf] : null,
         s: fresh ? [Math.round(RUN.seconds)] : null, c: fresh ? [Number(RUN.cost_usd || 0)] : null},
    lab: [tot.V, tot.X, tot.C],
    stageT: "Claim landscape", stageS: "One block per claim. Height: verified quotes behind its assessment. Colour: the judging label.",
    spec: L.spec, notes: L.notes,
    empty: L.cols ? "" : "No claims were extracted from any paper, so there is no claim landscape to draw. Each paper's page says why."
  };
}
function paperModel(d){
  const r = d.review || {}, rec = r.recommendation || {}, c = counts(d), run = d.run || {};
  const dcc = r.data_code_check || {}, nv = (dcc.verified || []).length, nf = (dcc.failed || []).length;
  const major = (r.documented_problems || []).filter(p => p.severity !== "minor").length;
  const sk = skyline(d), cost = (run.usage || {}).cost_usd;
  const notes = `<div class="note"><div class="k">Distinct quotes verified</div><div class="t big">${sk.total}</div></div>` +
    (sk.stats.top ? `<div class="note"><div class="k">Most cited</div><div class="t"><b>${esc(sk.stats.top.lab)}</b>, ${plural(sk.stats.top.v, "quote")}</div></div>` : "") +
    (sk.stats.pages ? `<div class="note"><div class="k">Pages of the paper with evidence</div><div class="t"><b>${sk.stats.pagesWith}</b> of ${sk.stats.pages}</div></div>` : "") +
    `<div class="note"><div class="k">Flagged locations</div><div class="t"><b style="color:var(--red)">${sk.stats.flagged}</b></div></div>` +
    `<div class="keyrow">${sk.RB.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">1 to 7+ quotes</span></div>` +
    `<div class="keyrow">${sk.RO.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">flagged</span></div>`;
  return {
    kicker: `Paper ${ORDER.indexOf(d.paper_id)} of ${D.dossiers.length} · ${esc(d.paper_id)}`,
    title: `${esc(short(d))}<span class="soft">${c.X ? `${c.X} of ${c.T} claims contradicted` : c.T ? "no claim contradicted" : "no claims assessed"}</span>`,
    lede: `${c.T ? `${c.V} verified, ${c.C} cannot be assessed. ` : "No claims were extracted. "}${nv + nf ? `${nv} of ${nv + nf} reproductions matched the paper. ` : ""}` +
          `${major ? `${plural(major, "major problem")} documented, each with its source.` : "No major problem documented."}`,
    why: esc(rec.rationale || ""),
    alerts: (d.error ? `<div class="card warn"><b>Pipeline error:</b> ${esc(d.error)}</div>` : "") +
            (d.ingest_warnings || []).map(w => `<div class="card warn"><b>Warning:</b> ${esc(w)}</div>`).join(""),
    decision: rec.decision || "-", decsub: `Recommendation · ${esc((rec.confidence || "unknown").toLowerCase())} confidence`,
    ro: {q: [run.citations_verified || 0], x: [c.X], p: nv + nf ? [nv, nv + nf] : null,
         s: run.seconds ? [Math.round(run.seconds)] : null, c: cost != null ? [Number(cost)] : null},
    lab: [c.V, c.X, c.C],
    stageT: "Evidence skyline", stageS: "One block per page, data sheet or reproduction step. Height: verified quotes found there. Orange: cited by a problem, a failed check or contradicting evidence.",
    spec: sk.spec, notes,
    empty: sk.total ? "" : "No verified quote for this paper, so there is no evidence skyline to draw."
  };
}

// the paper's sections, poured into the fixed slots of the mold
function paperSections(d){
  const r = d.review || {}, st = d.study || {}, rec = r.recommendation || {}, run = d.run || {}, ev = evMap(d);
  const dcc = r.data_code_check || {}, S = {};
  S.summary = `<div class="cols2"><p style="margin:0;font-size:16px">${esc(d.summary)}</p><div class="card" style="margin:0"><div class="kv">` +
    `<div>Design</div><div>${esc(st.design)}</div><div>Sample</div><div>${esc(st.population_and_sample_size)}</div><div>Data sources</div><div>${esc((st.data_sources||[]).join("; "))}</div></div></div></div>`;
  S.claims = (d.claims || []).map(cl => { const e = ev[cl.id] || {}, l = label(e) || "Cannot be assessed";
    return `<div class="card claim" id="claim-${esc(cl.id)}" style="--lc:${lcol(l)}"><div><div class="hd"><span class="id">${esc(cl.id)}</span>${badge(e)}<span class="pill">${esc(cl.importance)}</span><span class="muted small">${esc(e.confidence||"")} confidence</span></div>` +
      `<p class="stmt">${esc(cl.statement)}</p><div class="rep">Reported: ${esc(cl.reported_numbers)}</div>${citeList(cl.citations)}</div>` +
      `<div class="as">${e.rationale ? `<div style="color:var(--ink2)">${esc(e.rationale)}</div>` : `<div class="muted">No assessment.</div>`}` +
      (e.evidence || []).map(x => `<div class="ev"><span class="pill">${esc(x.effect)}</span> ${esc(x.finding)}</div>${citeList(x.citations)}`).join("") + `</div></div>`; }).join("")
    || `<div class="muted">No claims were extracted.</div>`;
  let h = `<div class="cols3">`;
  for (const [k, t] of [["verified","Reproduced"],["failed","Failed or mismatched"],["not_run","Could not be run"]]){
    const items = dcc[k] || [];
    h += `<div><div class="colh"><span>${t}</span><span class="pill">${items.length}</span></div>` + (items.length ? "" : `<div class="muted small">None.</div>`);
    for (const x of items){
      h += `<div class="card">${esc(x.description)}` +
           (k !== "not_run" ? `<div class="small muted" style="margin-top:6px">Reported <code>${esc(x.reported_value)}</code> · reproduced <code>${esc(x.reproduced_value)}</code></div>`
                            : `<div class="small muted" style="margin-top:4px">${esc(x.reason)}</div>`) + citeList(x.citations) + `</div>`;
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
  S.data = h;
  const order = {critical:0, major:1, minor:2};
  const probs = [...(r.documented_problems || [])].sort((a,b) => (order[a.severity]??3) - (order[b.severity]??3));
  h = probs.length ? "" : `<div class="muted">None documented.</div>`;
  for (const p of probs) h += `<div class="card"><div class="hd" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px">${sev(p.severity)}<b>${esc(p.category)}</b>${p.claim_ids&&p.claim_ids.length?`<span class="pill">affects ${esc(p.claim_ids.join(", "))}</span>`:""}</div><div style="color:var(--ink2)">${esc(p.problem)}</div>${citeList(p.citations)}</div>`;
  if ((d.automated_checks||[]).length){
    h += `<h3>Automated numeric checks</h3>`;
    for (const a of d.automated_checks) h += `<div class="card"><span class="pill">${esc(a.check)}</span> ${esc(a.detail)}${citeList([a.citation])}</div>`;
  }
  h += `<h3>Missing information</h3>` + ((r.missing_information||[]).length ? "" : `<div class="muted">None noted.</div>`);
  h += `<div class="cols2">` + (r.missing_information||[]).map(m => `<div class="card" style="margin:0">${esc(m.item)}<div class="small muted" style="margin-top:4px">Why it matters: ${esc(m.why_it_matters)}</div>${(m.citations||[]).length?citeList(m.citations):""}</div>`).join("") + `</div>`;
  S.gaps = h;
  S.questions = (r.questions_for_authors||[]).length ? `<ol class="q">` + r.questions_for_authors.map(q => `<li>${esc(q.question)}${(q.citations||[]).length?citeList(q.citations):""}</li>`).join("") + `</ol>` : `<div class="muted">None.</div>`;
  S.rec = `<div class="card"><div class="dec ${hot(rec.decision) ? "r" : "b"}" style="font-size:17px">${esc(rec.decision||"")} <span class="muted" style="font-weight:400">· ${esc(rec.confidence||"")} confidence</span></div><p style="margin:6px 0 0">${esc(rec.rationale||"")}</p></div>`;
  S.foot = `<div class="footer">${run.citations_verified||0} citations verified word for word against the source files, ${run.citations_rejected||0} rejected and removed. ` +
       `Page numbers are PDF page indices. Run: ${esc(run.seconds)} s · estimated $${Number((run.usage||{}).cost_usd||0).toFixed(3)} · ` +
       `${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", "))}` +
       `${(d.postprocessing_notes||[]).length ? "<br>Post-processing: " + esc(d.postprocessing_notes.join("; ")) : ""}</div>`;
  const cnt = {claims: (d.claims || []).length, data: nvf(dcc), gaps: probs.length, q: (r.questions_for_authors || []).length};
  return {S, cnt};
}
const nvf = dcc => ["verified", "failed", "not_run"].reduce((a, k) => a + (dcc[k] || []).length, 0);

// the collection's own sections, built once
function collectionBody(){
  const S = (D.collection || {}).summary || {};
  let h = S.overview ? `<h2><span class="ix">01</span>What the collection shows</h2><p style="max-width:80ch;font-size:16px;margin:0">${esc(S.overview)}</p>` : "";
  h += `<h2><span class="ix">02</span>Papers</h2><div class="cards">`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {}, c = counts(d), run = d.run || {}, probs = (d.review||{}).documented_problems || [];
    h += `<button class="pcard" data-go="${esc(d.paper_id)}"><div><div class="pn">${esc(short(d))}</div><div class="pid">${esc(d.paper_id)}</div></div>` +
         `<span class="dec ${hot(r.decision) ? "r" : "b"}">${esc(r.decision || "")} <span class="muted" style="font-weight:400">· ${esc(r.confidence || "")} confidence</span></span>` +
         `${claimSquares(d)}<div class="small muted">${c.V} verified · ${c.X} contradicted · ${c.C} cannot be assessed</div>` +
         `<div class="st"><span><b>${run.citations_verified || 0}</b> quotes</span><span><b>${probs.filter(p => p.severity !== "minor").length}</b> major problems</span></div></button>`;
  }
  h += `</div>`;
  const kindN = Object.fromEntries(KINDS.map(k => [k[0], 0]));
  let bands = "";
  for (const d of D.dossiers){
    const cs = paperCites(d); for (const c of cs) kindN[c._k]++;
    bands += `<div class="band"><div class="bl" data-go="${esc(d.paper_id)}">${esc(short(d))}<small>${plural(cs.length, "distinct quote")}</small></div><div>${honeycomb(cs)}</div></div>`;
  }
  h += `<div class="panel" style="margin-top:28px"><div class="ph"><h2><span class="ix">03</span>Where the quotes come from</h2><span class="sub">One hexagon per distinct verified quote, by the kind of file it was found in.</span></div>` +
       `<div class="keyrow" style="margin:12px 0 6px">${KINDS.filter(k => kindN[k[0]]).map(k => `<span><span class="sw" style="background:${k[2]}"></span>${k[1]} <span class="muted">${kindN[k[0]]}</span></span>`).join("")}</div>` +
       `<div class="bands">${bands}</div></div>`;
  const box = (title, items, f) => `<div class="card"><h3>${title}</h3>` + (items && items.length ? items.map(x => `<div style="margin-bottom:12px">${f(x)}${citeList(x.citations, true)}</div>`).join("") : `<div class="muted">None identified.</div>`) + `</div>`;
  const pidShort = p => { const d = D.dossiers.find(x => x.paper_id === p); return d ? short(d) : p; };
  const pidPills = list => (list || []).map(p => `<span class="pill go" data-go="${esc(p)}" title="${esc(p)}">${esc(pidShort(p))}</span>`).join(" ");
  const ids = x => pidPills(x.paper_ids);
  const ov = (D.collection||{}).overlaps || {}, oc = S.overlap_citations || {};
  h += `<h2><span class="ix">04</span>Across the collection</h2><div class="cols2">` +
    box("Conflicting findings across papers", S.conflicting_findings, x => `${esc(x.description)} ${ids(x)}`) +
    box("Studies that share data or resources", S.shared_data, x => `<b>${esc(x.resource)}</b>: ${esc(x.evidence)} ${ids(x)}`) +
    box("Common weaknesses", S.common_weaknesses, x => `${esc(x.issue)} ${ids(x)}`) +
    box("Further evidence needed", S.further_evidence_needed, x => `${esc(x.need)} ${ids(x)}`) + `</div>`;
  h += `<div class="card"><h3>Overlap detection by file hash, cohort name and accession ID</h3>` +
    (Object.keys(ov).length ? Object.entries(ov).map(([k, v]) => `<div><b>${esc(k)}</b> ${pidPills(v)}${citeList(oc[k], true)}</div>`).join("")
      : `<div class="muted">No data file, cohort name or accession ID appears in more than one paper.</div>`) + `</div>`;
  h += `<div class="footer">Run: ${esc(RUN.seconds)} s · estimated cost $${Number(RUN.cost_usd||0).toFixed(3)} · ${plural(RUN.papers || D.dossiers.length, "paper")} · ${esc(Object.entries(RUN.models_used||{}).map(([m,n])=>m+" ×"+n).join(", ") || RUN.model || "")}</div>`;
  return h;
}

// ---- applying a data set to the mold
let CHART = null;
function applyModel(M){
  swapText($("#kicker"), M.kicker);
  swapText($("#title"), M.title, 50);
  swapText($("#lede"), M.lede, 100);
  swapText($("#why"), M.why, 150);
  const dec = $("#dec"); dec.className = "led " + (M.decision === "-" ? "g" : hot(M.decision) ? "r" : "b");
  if (dec._str !== M.decision) led(dec, M.decision, true);
  swapText($("#decsub"), M.decsub, 80);
  for (const [k, , fmt] of READOUTS){ const el = $("#ro-" + k); roll(el, M.ro[k], fmt);
    el.className = "led " + (M.ro[k] == null ? "g" : k === "q" ? "b" : k === "x" && M.ro.x[0] ? "r" : ""); }
  const [V, X, C] = M.lab;
  $(".lbar .sv").style.flexGrow = V; $(".lbar .sx").style.flexGrow = X; $(".lbar .sc").style.flexGrow = C;
  tnum($("#nV"), V); tnum($("#nX"), X); tnum($("#nC"), C);
  swapText($("#stageT"), M.stageT); swapText($("#stageS"), M.stageS, 60);
  CHART.set(M.spec);
  const msg = $("#chartmsg"); msg.textContent = M.empty; msg.classList.toggle("on", !!M.empty);
  return [[$("#alerts"), M.alerts], [$("#notes"), M.notes, 80], [$("#flat"), flatGrid(M.spec), 120]];
}
function swapBody(sum){
  const b = $("#body"), S = $("#bodySum"), P = $("#bodyPaper");
  if (!S.hidden === sum && !P.hidden === !sum) return;
  const live = !REDUCED && b.offsetParent !== null, h0 = b.getBoundingClientRect().height;
  S.hidden = !sum; P.hidden = sum;
  if (!live) return;
  const h1 = b.getBoundingClientRect().height;
  if (b._anim) b._anim.cancel();
  b.style.overflow = "hidden";
  const a = b._anim = b.animate([{height: h0 + "px"}, {height: h1 + "px"}], {duration: 700, easing: EASE_CSS});
  a.onfinish = a.oncancel = () => { b.style.overflow = ""; };
  (sum ? S : P).animate([{opacity: 0, transform: "translateY(18px)"}, {opacity: 1, transform: "none"}], {duration: 560, easing: EASE_CSS});
}
function scroller(){ const m = $("#main"); return m.scrollHeight > m.clientHeight + 1 && getComputedStyle(m).overflowY !== "visible" ? m : document.scrollingElement; }

let CURRENT = null;
function show(v){
  const prev = CURRENT, d = D.dossiers.find(x => x.paper_id === v);
  if (v === prev){ scroller().scrollTo({top: 0, behavior: REDUCED ? "auto" : "smooth"}); return; }
  CURRENT = v; closeEvidence();
  const first = flipFirst([$("#ropanel"), $("#stage"), $("#body")]);
  const fills = applyModel(d ? paperModel(d) : summaryModel());
  if (d){
    const {S, cnt} = paperSections(d); let i = 0;
    for (const [k, html] of Object.entries(S)) fills.push([document.querySelector(`[data-slot="${k}"]`), html, 40 * i++]);
    tnum($("#cntClaims"), cnt.claims); tnum($("#cntData"), cnt.data); tnum($("#cntGaps"), cnt.gaps); tnum($("#cntQ"), cnt.q);
  }
  fillAll(fills);
  swapBody(!d);
  flipPlay(first);
  moveNav(v);
  // between papers the reader stays where they are, so the same section of the next paper replaces the one they were reading
  if (prev !== null && (prev === "summary") !== (v === "summary")) scroller().scrollTo({top: 0, behavior: REDUCED ? "auto" : "smooth"});
  if (decodeURIComponent(location.hash.slice(1)) !== v) history.replaceState(null, "", "#" + encodeURIComponent(v));
}
function step(dir){ const i = ORDER.indexOf(CURRENT), j = Math.max(0, Math.min(ORDER.length - 1, i + dir)); if (j !== i) show(ORDER[j]); }

function renderNav(){
  let h = `<button data-v="summary"><div class="pn">Collection</div><div class="ps">${plural(D.dossiers.length, "paper")} · claim landscape</div></button><div class="sep">Papers</div>`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {};
    h += `<button data-v="${esc(d.paper_id)}"><div class="pn">${esc(short(d))}</div>` +
         `<div class="ps">${claimSquares(d)}<span class="dec ${hot(r.decision) ? "r" : "b"}">${esc(r.decision||"")}</span></div></button>`;
  }
  $("#nav").insertAdjacentHTML("beforeend", h);
  $("#pips").innerHTML = ORDER.map((v, i) => { const d = D.dossiers.find(x => x.paper_id === v), dec = d ? ((d.review||{}).recommendation||{}).decision : "";
    return `<i data-v="${esc(v)}" class="${d ? (hot(dec) ? "r" : "b") : ""}" data-tip="${esc(d ? short(d) : "Collection")}" data-tipb="${esc(d ? dec || "" : plural(D.dossiers.length, "paper"))}"></i>`; }).join("");
}
function moveNav(v){
  const nav = $("#nav"), ind = $("#navind"), b = [...nav.querySelectorAll("button[data-v]")].find(x => x.dataset.v === v);
  nav.querySelectorAll("button[data-v]").forEach(x => x.classList.toggle("active", x === b));
  if (b){
    ind.style.width = b.offsetWidth + "px"; ind.style.height = b.offsetHeight + "px";
    ind.style.transform = `translate(${b.offsetLeft}px,${b.offsetTop}px)`;
    if (nav.scrollWidth > nav.clientWidth + 1) nav.scrollTo({left: b.offsetLeft - 24, behavior: REDUCED ? "auto" : "smooth"});
    else if (b.offsetTop < nav.scrollTop || b.offsetTop + b.offsetHeight > nav.scrollTop + nav.clientHeight) nav.scrollTo({top: b.offsetTop - 60, behavior: REDUCED ? "auto" : "smooth"});
  }
  const i = ORDER.indexOf(v), n = ORDER.length;
  document.querySelectorAll("#pips i").forEach((p, j) => p.classList.toggle("on", j === i));
  $("#prev").disabled = i <= 0; $("#next").disabled = i >= n - 1;
  $("#pos").textContent = i ? `Paper ${i} / ${n - 1}` : "Collection";
  const nx = ORDER[i + 1], nd = D.dossiers.find(x => x.paper_id === nx);
  $("#nextname").textContent = nd ? `Next: ${short(nd)}` : "Last paper";
}

function closeEvidence(){
  $("#app").classList.remove("ev");
  document.querySelectorAll(".cite.active").forEach(b => b.classList.remove("active"));
}
function showEvidence(c, btn){
  document.querySelectorAll(".cite.active").forEach(b => b.classList.remove("active"));
  if (btn && btn.classList.contains("cite")) btn.classList.add("active");
  const opening = !$("#app").classList.contains("ev");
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
  if (!REDUCED) $("#aside .body").animate([{opacity: 0, transform: "translateX(24px)"}, {opacity: 1, transform: "none"}], {duration: 460, delay: opening ? 120 : 0, easing: EASE_CSS, fill: "backwards"});
  const first = document.querySelector("#aside .hl, #aside .ln.hit, #aside tr.hit");
  const go = () => first && first.scrollIntoView({block:"center"});
  const img = document.querySelector("#aside img");
  if (img && !img.complete) img.onload = go; else setTimeout(go, opening ? 440 : 60);  // after the column has opened
}

// one delegated handler for every clickable thing
document.addEventListener("click", ev => {
  const t = ev.target.closest("[data-i],[data-claim],[data-go],[data-v],[data-step],#closeev");
  if (!t) return;
  if (t.id === "closeev") return closeEvidence();
  if (t.dataset.step) return step(+t.dataset.step);
  if (t.dataset.v) return show(t.dataset.v);
  if (t.dataset.go){ ev.preventDefault(); return show(t.dataset.go); }
  if (t.dataset.i !== undefined) return showEvidence(CITES[+t.dataset.i], t);
  if (t.dataset.claim){
    const same = t.dataset.pid === CURRENT, id = "claim-" + t.dataset.claim;
    if (!same) show(t.dataset.pid);
    setTimeout(() => { const el = document.getElementById(id); if (!el) return;
      el.scrollIntoView({behavior: REDUCED ? "auto" : "smooth", block: "start"});
      el.animate([{boxShadow: "0 0 0 3px rgba(240,71,26,.55)"}, {boxShadow: "0 0 0 3px rgba(240,71,26,0)"}], {duration: 1600, delay: 300}); }, same ? 0 : 760);
  }
});
document.addEventListener("keydown", ev => {
  if (ev.key === "Escape") return closeEvidence();
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.target.closest("input,textarea,select,[contenteditable]")) return;
  if (ev.key === "ArrowRight" || ev.key === "ArrowLeft"){ ev.preventDefault(); step(ev.key === "ArrowRight" ? 1 : -1); }
});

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
  $("#ros").innerHTML = READOUTS.map(([k, l]) => `<div class="ro"><div class="win"><span class="led" id="ro-${k}" data-cell="5"></span></div><div class="l">${l}</div></div>`).join("");
  renderNav();
  $("#bodySum").innerHTML = collectionBody();
  CHART = new Iso($("#chart"));
  // LED displays pick their dot size from the room they have
  let pend = 0;
  new ResizeObserver(() => { cancelAnimationFrame(pend); pend = requestAnimationFrame(() => {
    document.querySelectorAll(".led").forEach(el => { el._avail = null; if (el._str != null) led(el, el._str, false); });
    if (CURRENT) moveNav(CURRENT); }); }).observe($("#main"));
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
