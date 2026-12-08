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
import threading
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


_BUILD_LOCK = threading.Lock()  # _TEXTPAGES is shared: one build at a time (the demo launcher builds while serving)


def build_viewer(out_root: Path, collection_dir: Path, log=print) -> Path:
    """Write <out_root>/index.html (+ viewer_assets/): the offline viewer of a finished run."""
    data = build_data(out_root, collection_dir)
    out = Path(out_root) / "index.html"
    out.write_text(render_page(data), encoding="utf-8")
    log(f"Viewer: {out} ({len(data['evidence'])} citations linked, {len(data['pages'])} PDF pages rendered)")
    return out


def render_page(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return TEMPLATE.replace("__DATA__", payload).replace("__TITLE__", html.escape(f"Review dossiers — {data.get('collection_name', '')}"))


def build_data(out_root: Path, collection_dir: Path, assets_name: str = "viewer_assets") -> dict:
    """Everything the viewer shows, from the dossiers written so far in out_root (a run may still be going on):
    dossiers, collection summary, run report, and for every citation where it points (PDF page image + highlight
    boxes, table window, text lines). Page images go to out_root/<assets_name>/."""
    with _BUILD_LOCK:
        return _build_data(Path(out_root), Path(collection_dir), assets_name)


def _build_data(out_root: Path, collection_dir: Path, assets_name: str = "viewer_assets") -> dict:
    _TEXTPAGES.clear()  # keyed by id(page): valid only while this build holds its pages open
    assets = out_root / assets_name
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
                    pages[pk] = {"img": f"{assets_name}/{img.name}", "w": doc[pno - 1].rect.width,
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

    return {"dossiers": dossiers, "collection": coll, "run": run_report, "evidence": evidence, "files": files,
            "pages": pages, "collection_name": collection_dir.name}


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
/* VOICE work: the audit a referee hands to an editor, every statement traceable
   IDEA one instrument, many specimens: the page is a fixed mold, and switching paper re-sets its figures, blocks and sections in place
   PICTURE a colour band whose hue is the verdict (cobalt: publishable soon, vermilion: major revision or reject), a glass card with the
           recommendation, white figure cards, an isometric claim landscape that re-forms into each paper's evidence skyline
   COLOUR plain milk-white ground, near-black ink, cobalt for verified evidence, vermilion for contradicted or flagged, warm greys for unknown
   TYPE system display sans 600 for titles, big 500 figures whose secondary part (decimals, "/ total") is lighter, system sans for text
   LAYOUT laptop: paper tabs in the band, finding left and recommendation right, chart card beside four figure cards, then section cards */
@property --g1{syntax:"<color>";inherits:true;initial-value:#2d313a}
@property --g2{syntax:"<color>";inherits:true;initial-value:#5b6372}
@property --g3{syntax:"<color>";inherits:true;initial-value:#c3c8d0}
@property --tint{syntax:"<color>";inherits:true;initial-value:#e6e8ee}
@property --acc{syntax:"<color>";inherits:true;initial-value:#4b5263}
:root{
  --bg:#f2f3f7; --surf:#fff; --surf2:#f5f6f9; --surf3:#eceef3; --line:#e7e9ef; --line2:#d8dbe3; --ink:#141721; --ink2:#3a3f4c; --muted:#6b7282; --faint:#a3a9b5;
  --blue:#2a55e5; --blue-bg:#edf1ff; --blue-line:#c9d5fb; --red:#e8430f; --red-bg:#fff1ea; --red-line:#ffc9b3;
  --grey:#c8c2b6; --grey-bg:#eceef2;
  --sans:"Segoe UI Variable Text","SF Pro Text",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --display:"Segoe UI Variable Display","SF Pro Display",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:ui-monospace,"Cascadia Mono","SFMono-Regular",Consolas,monospace;
  --ease:cubic-bezier(.22,.8,.24,1);
  --r:20px; --gap:24px;
  --sh1:0 1px 2px rgba(16,22,40,.06);
  --shc:0 1px 2px rgba(16,22,40,.04),0 18px 40px -30px rgba(16,22,40,.28);
  --sh3:0 26px 50px -24px rgba(16,22,40,.3);
  color-scheme:light;
}
.tone-b{--g1:#1c46c4;--g2:#2f7ad8;--g3:#a8d1f4;--tint:#dce5ff;--acc:#2a55e5}
.tone-r{--g1:#7a1007;--g2:#cf3a0e;--g3:#f5a45e;--tint:#ffe2d4;--acc:#e0400e}
.tone-g{--g1:#2d313a;--g2:#5b6372;--g3:#c3c8d0;--tint:#e6e8ee;--acc:#4b5263}
*{box-sizing:border-box;min-width:0}
html,body{margin:0;height:100%}
body{font:15px/1.55 var(--sans);color:var(--ink);background:var(--bg);overflow:hidden;-webkit-font-smoothing:antialiased}
a{color:var(--blue);text-decoration:none} a:hover{text-decoration:underline}
button{font:inherit;color:inherit}
code{font:13px var(--mono);background:var(--surf2);border:1px solid var(--line);border-radius:5px;padding:0 5px;overflow-wrap:anywhere}
::selection{background:#ffd9c9}
[hidden]{display:none !important}
kbd{font:600 11.5px var(--mono);border:1px solid var(--line2);border-bottom-width:2px;border-radius:5px;padding:0 5px;background:var(--surf);color:var(--ink2)}

/* layout: the evidence column exists only while a source is open */
.app{display:grid;grid-template-columns:minmax(0,1fr) 0;height:100%;transition:grid-template-columns .42s var(--ease)}
.app.ev{grid-template-columns:minmax(0,1fr) minmax(380px,42%)}
main{overflow:auto;container-type:inline-size;background:radial-gradient(1300px 520px at 50% -220px,var(--tint),transparent 70%) var(--bg);background-attachment:local;
  transition:--g1 .9s var(--ease),--g2 .9s var(--ease),--g3 .9s var(--ease),--tint .9s var(--ease),--acc .9s var(--ease)}
aside{border-left:1px solid var(--line);background:var(--surf);overflow:auto;display:flex;flex-direction:column;box-shadow:-24px 0 50px -40px rgba(16,22,40,.5)}
.app:not(.ev) aside{visibility:hidden}
.in{max-width:1320px;margin:0 auto;padding-left:clamp(18px,3vw,44px);padding-right:clamp(18px,3vw,44px)}

/* the top bar: brand, paper tabs, language; light and quiet */
.bar{position:sticky;top:0;z-index:8;background:rgba(242,243,247,.8);backdrop-filter:saturate(1.5) blur(14px);-webkit-backdrop-filter:saturate(1.5) blur(14px);
  box-shadow:0 1px 0 rgba(16,22,40,.06);color:var(--ink)}
.bar .in{height:66px;display:flex;align-items:center;gap:18px}
.brand{display:flex;align-items:center;gap:11px;flex:none;font:650 16px var(--display);letter-spacing:-.01em;white-space:nowrap}
.mark{display:grid;grid-template-columns:repeat(3,6px);gap:2px;flex:none}
.mark i{width:6px;height:6px;border-radius:1.5px;background:var(--ink)}
.mark i.o{background:var(--red);animation:blink 2.4s steps(1) infinite} .mark i.e{background:transparent}
@keyframes blink{50%{background:var(--blue)}}
nav{position:relative;display:flex;margin:0 auto;padding:4px;overflow-x:auto;scrollbar-width:none;border-radius:999px;flex:0 1 auto;background:#e5e7ed}
nav::-webkit-scrollbar{display:none}
#navlist{display:contents}
nav button{flex:none;border:0;background:none;color:var(--muted);padding:8px 16px;border-radius:999px;font:500 14px/1.2 var(--sans);cursor:pointer;
  display:flex;align-items:center;gap:8px;position:relative;z-index:1;white-space:nowrap;transition:color .25s}
nav button:hover,nav button.active{color:var(--ink)}
nav .dot{width:7px;height:7px;border-radius:50%;background:var(--faint);flex:none}
nav .dot.r{background:var(--red)} nav .dot.b{background:var(--blue)}
nav .ind{position:absolute;left:0;top:0;z-index:0;border-radius:999px;background:#fff;box-shadow:0 1px 2px rgba(16,22,40,.08),0 6px 14px -8px rgba(16,22,40,.3);
  pointer-events:none;transition:transform .5s var(--ease),width .5s var(--ease),height .5s var(--ease)}
.tools{display:flex;gap:10px;align-items:center;flex:none}
.lang{display:flex;background:#e5e7ed;border-radius:999px;padding:3px}
.lang button{border:0;background:none;color:var(--muted);border-radius:999px;padding:5px 11px;font:600 12px var(--sans);cursor:pointer;transition:background .25s,color .25s,box-shadow .25s}
.lang button.on{background:#fff;color:var(--ink);box-shadow:0 1px 2px rgba(16,22,40,.12)}

/* the message: what the review found, in plain words, and the recommendation beside it */
.top{padding:38px 0 34px}
.hero{display:grid;grid-template-columns:minmax(0,1fr) clamp(300px,31%,390px);gap:48px;align-items:center}
@container (max-width:860px){.hero{grid-template-columns:1fr;gap:34px}}
.kicker{display:inline-flex;align-items:center;gap:8px;max-width:100%;font:600 12.5px/1.3 var(--sans);color:var(--ink2);background:#fff;border:1px solid var(--line);
  border-radius:999px;padding:6px 13px 6px 11px;margin-bottom:18px;box-shadow:var(--sh1);overflow-wrap:anywhere}
.kicker::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--acc);flex:none}
h1{font:650 clamp(32px,3.7vw,52px)/1.05 var(--display);letter-spacing:-.035em;margin:0;color:var(--ink)}
h1 .soft{color:var(--faint);display:block}
.acts{display:flex;gap:10px;margin-top:26px;flex-wrap:wrap}
.pbtn{height:44px;border-radius:999px;border:1px solid var(--line2);background:#fff;color:var(--ink);padding:0 20px;font:500 14.5px var(--sans);display:inline-flex;gap:9px;
  align-items:center;cursor:pointer;white-space:nowrap;box-shadow:var(--sh1);transition:transform .2s var(--ease),box-shadow .2s,opacity .2s,background .2s}
.pbtn:hover:not(:disabled){transform:translateY(-2px);box-shadow:0 14px 26px -16px rgba(16,22,40,.4)}
.pbtn:active:not(:disabled){transform:translateY(1px)}
.pbtn:disabled{opacity:.4;cursor:default}
.pbtn.dark{background:var(--ink);border-color:var(--ink);color:#fff}
.pbtn.sq{width:44px;padding:0;justify-content:center;font-size:17px}
.pbtn.sm{height:36px;padding:0 15px;font-size:13.5px;gap:7px}
.pbtn svg{width:16px;height:16px;flex:none}
.pbtn.sm svg{width:14px;height:14px}
/* the recommendation: a small deck of cards; the top one names the verdict in its colour */
.rec{position:relative;margin-top:22px}
.rec::before,.rec::after{content:"";position:absolute;border-radius:22px;height:70px;pointer-events:none;background:#fff;border:1px solid var(--line)}
.rec::before{left:10%;right:10%;top:-22px;opacity:.5}
.rec::after{left:5%;right:5%;top:-11px;opacity:.8}
.glass{position:relative;z-index:1;border-radius:22px;padding:20px 24px 24px;background:#fff;border:1px solid var(--line);box-shadow:0 34px 60px -38px rgba(16,22,40,.42)}
.glass::before{content:"";position:absolute;left:26px;right:26px;top:-1px;height:3px;border-radius:0 0 3px 3px;background:var(--acc)}
.glass .cap{display:flex;justify-content:space-between;gap:10px;font:600 11.5px var(--sans);letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
#dec{font:650 clamp(28px,2.7vw,36px)/1.08 var(--display);letter-spacing:-.03em;margin:20px 0 12px;text-align:center;min-height:1.08em;color:var(--acc)}
#decsub{display:block;width:max-content;max-width:100%;margin:0 auto;padding:4px 13px;border-radius:999px;background:var(--tint);font-size:13px;color:var(--ink2)}
#decsub:empty{display:none}
#decdef{text-align:center;font-size:13.5px;color:var(--muted);margin-top:12px;line-height:1.45}
#decdef:empty{display:none}
#alerts .card{background:var(--red-bg);color:var(--ink2);margin:16px 0 0}

/* the dashboard: the chart in the middle, everything else around it */
@property --p{syntax:"<number>";inherits:false;initial-value:0}
.wrap{padding-bottom:90px;position:relative}
.dash3{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.34fr) minmax(0,1fr);grid-template-rows:auto 1fr;
  grid-template-areas:"l c r" "l b r";gap:var(--gap);align-items:start}
.dash3.pv{grid-template-areas:"l c r" "b b b"}
.colL{grid-area:l} .colC{grid-area:c} .colR{grid-area:r} #sideB{grid-area:b}
.colL,.colC,.colR{display:flex;flex-direction:column;gap:var(--gap);min-width:0}
.colL > .slot,.colR > .slot,#sideB{display:flex;flex-direction:column;gap:var(--gap)}
#sideB:empty{display:none}
@container (max-width:1120px){.dash3,.dash3.pv{grid-template-columns:minmax(0,1fr) minmax(0,1fr);grid-template-rows:auto;grid-template-areas:"c c" "l r" "b b"}}
@container (max-width:720px){.dash3,.dash3.pv{grid-template-columns:1fr;grid-template-areas:"c" "r" "l" "b"}}
.cardx,.sec{background:var(--surf);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shc);padding:24px 26px}
.ph{display:flex;justify-content:space-between;gap:10px 16px;align-items:flex-start;flex-wrap:wrap}
.ph h2{margin:0;font:650 17px/1.25 var(--display);color:var(--ink);letter-spacing:-.012em}
.ph .sub{margin:4px 0 0;font-size:13px;color:var(--muted);max-width:60ch}
.notice{display:flex;gap:14px;align-items:center;background:linear-gradient(180deg,#f4f7ff,#ebf0ff);border:1px solid var(--blue-line);box-shadow:var(--shc);
  border-radius:18px;padding:13px 18px;color:#4a5a85;font-size:13px;line-height:1.4}
.notice b{display:block;font:650 14px/1.3 var(--display);color:#1c2a52;margin-bottom:1px}
.spark{flex:none;width:34px;height:34px;border-radius:50%;background:#fff;color:var(--blue);display:grid;place-items:center;font-size:15px;box-shadow:var(--sh1)}
.spark svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.lstats{display:flex;flex-wrap:wrap;gap:8px 22px;margin-top:8px}
.lstats > span{border-left:3px solid var(--c);padding:0 0 0 10px;font-size:13px;color:var(--muted);display:flex;gap:7px;align-items:baseline}
.lstats b{font:500 22px/1.1 var(--display);letter-spacing:-.02em;color:var(--ink);font-variant-numeric:tabular-nums}
.lbar{display:flex;height:6px;border-radius:3px;background:var(--grey-bg);overflow:hidden;margin:14px 0 2px}
.lbar i{flex:0 0 0;flex-grow:0;transition:flex-grow 1s var(--ease);box-shadow:inset -2px 0 0 var(--surf)}
.lbar .sv{background:var(--blue)} .lbar .sx{background:var(--red)} .lbar .sc{background:var(--grey)}
.hlbox:has(.lede:empty){display:none}
.lede{margin:0;font-size:13.5px;line-height:1.5;color:#24314f}
.ros{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:16px}
.ro{position:relative;border:1px solid var(--line);border-radius:16px;padding:12px 14px 14px;display:flex;flex-direction:column;min-height:120px;background:var(--surf)}
.ro .lab{align-self:flex-start;font-size:12px;padding:2px 10px 2px 8px;max-width:100%;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ro .fig{font-size:clamp(22px,1.9vw,28px);padding-top:14px}
.ro .rs{font-size:12px;line-height:1.35;margin-top:4px;padding-right:30px}
.ring{position:absolute;right:12px;bottom:13px;width:24px;height:24px;border-radius:50%;
  background:conic-gradient(var(--blue) calc(var(--p) * 1%),var(--grey-bg) 0);transition:--p 1.1s var(--ease),opacity .3s;
  -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 4.5px),#000 calc(100% - 4px));mask:radial-gradient(farthest-side,transparent calc(100% - 4.5px),#000 calc(100% - 4px))}
.ring.off{opacity:.25}
.ro .mi{position:absolute;right:12px;bottom:11px;color:var(--faint)}
.ro .mi svg,.who .av svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round;display:block}
.ic{width:40px;height:40px;border-radius:50%;background:var(--surf2);display:grid;place-items:center;color:var(--ink2);flex:none}
.ic svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.ic.r{background:var(--red-bg);color:var(--red)} .ic.b{background:var(--blue-bg);color:var(--blue)}
.fig{display:block;font:500 clamp(30px,2.9vw,40px)/1 var(--display);letter-spacing:-.035em;margin-top:auto;padding-top:18px;
  font-variant-numeric:tabular-nums;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;transition:color .4s}
.fig .lt,.fig.g{color:var(--faint)}
.rs{font-size:13px;color:var(--muted);margin-top:8px;min-height:1.4em}
.up{color:var(--blue);font-weight:600} .dn{color:var(--red);font-weight:600}
/* side cards */
.who{display:flex;flex-direction:column;align-items:center;text-align:center;gap:2px;margin-bottom:6px}
.who .av{width:54px;height:54px;border-radius:50%;background:linear-gradient(140deg,var(--g3),var(--g2) 45%,var(--g1));display:grid;place-items:center;color:#fff;margin-bottom:8px;
  box-shadow:0 12px 22px -12px var(--g1)}
.who b{font:600 17px/1.25 var(--display);overflow-wrap:anywhere}
.who small{color:var(--muted);font-size:13px}
.plist{display:grid;gap:2px}
.prow2{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:10px;align-items:center;text-align:left;border:0;background:none;border-radius:14px;padding:9px 10px;cursor:pointer;transition:background .18s,transform .18s var(--ease)}
.prow2:hover{background:var(--surf2);transform:translateX(2px)}
.prow2 b{display:block;font-weight:600;font-size:14px}
.prow2 small{display:block;font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.dpill{font:600 12px var(--sans);border-radius:8px;padding:3px 9px;white-space:nowrap;background:var(--blue-bg);color:var(--blue)}
.dpill.r{background:var(--red-bg);color:var(--red)}
.sumt.sm{font-size:14.5px;line-height:1.6}
.colL .kv,.colR .kv{grid-template-columns:1fr;gap:2px;font-size:13.5px}
.colL .kv > div:nth-child(odd),.colR .kv > div:nth-child(odd){font-size:11.5px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;margin-top:10px}
.colL .kv > div:first-child,.colR .kv > div:first-child{margin-top:0}
.slot{display:flow-root}
#body{margin-top:0}
.sec{margin-top:var(--gap)}
.sec > h2:first-child{margin-top:0;font-size:19px}
.lower{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:var(--gap);margin-top:var(--gap);align-items:start}
.lower > *{margin:0}
@container (max-width:960px){.lower{grid-template-columns:1fr}}
/* reading on demand: a long text shows its first lines, the rest opens in place */
.clamp p{display:-webkit-box;-webkit-line-clamp:var(--l,6);-webkit-box-orient:vertical;overflow:hidden;margin:12px 0 0}
.clamp.open p{display:block}
.more{border:0;background:none;color:var(--blue);font:600 13px var(--sans);padding:6px 0 0;cursor:pointer}
.more:hover{text-decoration:underline}
/* how the review ran: one bar per paper (they run side by side), then the collection summary */
.jy{container-type:inline-size}
.jy .jtools{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.jy .stats{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:12px;margin-top:18px;padding-bottom:18px;border-bottom:1px solid var(--line)}
@container (max-width:900px){.jy .stats{grid-template-columns:repeat(3,minmax(0,1fr))}}
.jy .st{font-size:12.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.jy .st b{display:block;font:550 21px/1.25 var(--display);color:var(--ink);letter-spacing:-.02em;margin-top:2px;font-variant-numeric:tabular-nums}
.gantt{display:grid;gap:10px;margin-top:18px}
.gr,.gaxis{display:grid;grid-template-columns:118px minmax(0,1fr) 108px;gap:14px;align-items:center}
.gr .gn{font-size:13px;font-weight:600;color:var(--ink2);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.gr .gn[data-go]{cursor:pointer} .gr .gn[data-go]:hover{color:var(--blue)}
.gr .gt{position:relative;height:12px;border-radius:6px;background:repeating-linear-gradient(90deg,transparent 0 calc(var(--tk) - 1px),#dfe2e9 calc(var(--tk) - 1px) var(--tk)),var(--surf2)}
.gr .gb{position:absolute;top:0;bottom:0;border-radius:6px;background:var(--c);transform-origin:left;animation:grow .9s var(--ease) backwards;animation-delay:calc(var(--i) * 70ms + 150ms)}
@keyframes grow{from{transform:scaleX(0)}}
.gr .gv{font-size:12.5px;color:var(--muted);text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.gaxis{font-size:11.5px;color:var(--faint)}
.gaxis .ax{display:flex;justify-content:space-between}
@container (max-width:560px){.jy .stats{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:14px}.gr,.gaxis{grid-template-columns:96px minmax(0,1fr) 92px;gap:10px}}
/* questions for the authors: one tile each */
.qgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px;margin-top:16px}
.qt{background:var(--surf2);border-radius:16px;padding:14px 16px;font-size:14px;line-height:1.5;color:var(--ink2)}
.qt .qn{display:block;font:650 12px var(--mono);color:var(--acc);margin-bottom:6px}
.qt .cites{margin-top:8px}

/* type */
h2{font:600 22px/1.2 var(--display);letter-spacing:-.015em;margin:0 0 6px;display:flex;align-items:center;flex-wrap:wrap;color:var(--ink)}
h2 .ix{font:600 11.5px var(--mono);color:var(--muted);background:var(--surf2);border-radius:999px;padding:3px 9px;margin-right:12px}
h2 .cnt{font:600 13px var(--mono);color:var(--muted);margin-left:10px}
.sub{color:var(--muted);margin:0 0 16px;font-size:14.5px;max-width:80ch}
h3{font-size:15.5px;font-weight:650;margin:20px 0 8px;display:flex;align-items:center;gap:8px}
p{color:var(--ink2)}
.muted{color:var(--muted)} .small{font-size:13.5px}

/* the collection dashboard */
.dash{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin-top:14px;align-items:start}
.dash > .sec{margin:0;height:100%}
.dash .s2{grid-column:span 2} .dash .s3{grid-column:1 / -1}
@container (max-width:980px){.dash{grid-template-columns:1fr}.dash .s2,.dash .s3{grid-column:auto}}
.ph .tag{font:600 12.5px var(--sans);border-radius:999px;padding:4px 12px;background:var(--surf2);color:var(--ink2);white-space:nowrap}
.tag.r{background:var(--red);color:#fff} .tag.b{background:var(--blue);color:#fff}
.hlbox{display:flex;gap:14px;align-items:flex-start;background:var(--blue-bg);border-radius:18px;padding:16px 18px;margin-top:16px}
.hlbox .spark{flex:none;width:34px;height:34px;border-radius:50%;background:#fff;color:var(--blue);display:grid;place-items:center;font-size:16px}
.hlbox .sumt{color:#24314f}
.board{display:grid;gap:6px;margin-top:14px}
.brow{display:grid;grid-template-columns:34px minmax(0,1fr) auto;gap:10px;align-items:center;text-align:left;border:0;background:none;border-radius:16px;padding:9px 10px;cursor:pointer;transition:background .18s,transform .18s var(--ease)}
.brow:hover{background:var(--surf2);transform:translateX(2px)}
.brow:first-child{background:var(--red-bg)}
.brow .rk{font:600 13px var(--mono);color:var(--muted)}
.brow b{display:block;font-weight:600;font-size:14px}
.brow small{display:block;color:var(--muted);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.brow .q{font:600 12.5px var(--sans);color:var(--red);white-space:nowrap}
.kstats{display:flex;flex-wrap:wrap;gap:10px 24px;margin:14px 0 6px}
.ks{border-left:3px solid var(--c);padding:1px 0 1px 10px;font-size:13px;color:var(--muted)}
.ks b{font:500 20px/1.1 var(--display);letter-spacing:-.02em;color:var(--ink);margin-right:6px}
.heat{display:grid;gap:5px;margin-top:16px;align-items:center}
.heat .hc{font-size:12px;color:var(--muted);writing-mode:vertical-rl;transform:rotate(180deg);justify-self:center;align-self:end;white-space:nowrap;max-height:96px;overflow:hidden;text-overflow:ellipsis;cursor:pointer;padding:2px 0 4px}
.heat .hc:hover{color:var(--blue)}
.heat .hr{font-size:12px;line-height:1.2;color:var(--ink2);padding-right:6px;overflow-wrap:break-word}
.hm{height:38px;border-radius:9px;background:#f1f2f6;display:grid;place-items:center;font:600 12.5px var(--sans);color:#fff;cursor:pointer;transition:transform .15s var(--ease),box-shadow .15s}
.hm:hover{transform:scale(1.06);box-shadow:0 8px 16px -10px rgba(0,0,0,.4)}
.hm.e{cursor:default} .hm.e:hover{transform:none;box-shadow:none}
.hm.v0{background:rgba(232,67,15,var(--a))} .hm.v1{background:rgba(255,128,80,var(--a))} .hm.v2{background:rgba(150,140,125,var(--a))}
.hm.mx{outline:2px solid var(--ink);outline-offset:1px}
.tabbar{display:flex;gap:4px;flex-wrap:wrap;border-bottom:1px solid var(--line);margin:0 -4px;padding:0 4px}
.tab{border:0;background:none;padding:10px 14px 12px;font:500 14px var(--sans);color:var(--muted);cursor:pointer;position:relative;display:flex;gap:7px;align-items:center;transition:color .2s}
.tab::after{content:"";position:absolute;left:10px;right:10px;bottom:-1px;height:2px;border-radius:2px;background:var(--ink);transform:scaleX(0);transition:transform .3s var(--ease)}
.tab.on{color:var(--ink)} .tab.on::after{transform:none}
.tab .n{font:600 11.5px var(--sans);background:var(--surf2);border-radius:999px;padding:1px 8px;color:var(--ink2)}
.tabbar.pills{border:0;gap:6px;margin:0 0 14px;padding:0}
.pills .tab{border-radius:999px;padding:7px 13px;background:var(--surf2);font-size:13px;transition:background .2s,color .2s}
.pills .tab::after{display:none}
.pills .tab:hover{color:var(--ink)}
.pills .tab.on{background:var(--ink);color:#fff}
.pills .tab.on .n{background:rgba(255,255,255,.2);color:#fff}
.tp{display:none;padding-top:12px} .tp.on{display:grid;gap:8px;animation:rise .45s var(--ease)}
@keyframes rise{from{opacity:0;transform:translateY(8px)}}
.tp .row{background:var(--surf2);border-radius:16px;padding:13px 16px;color:var(--ink2)}
.tp .row .cites{margin-top:8px}
.lab{display:inline-flex;align-items:center;gap:7px;font:600 12.5px var(--sans);padding:3px 11px 3px 9px;border-radius:999px;background:var(--blue-bg);color:var(--blue)}
.lab::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.lab.l-failed{background:var(--red-bg);color:var(--red)} .lab.l-not_run{background:var(--grey-bg);color:#6f685c}
.fig.sm{font-size:30px;padding:0;margin:0}

/* charts */
.chart{position:relative;min-height:140px;margin-top:8px}
.chartmsg{position:absolute;inset:0;display:grid;place-items:center;text-align:center;padding:24px;color:var(--muted);opacity:0;transition:opacity .4s;pointer-events:none}
.chartmsg.on{opacity:1}
svg.iso{display:block;overflow:visible}
svg.iso .tile{fill:#eceef3;stroke:#fff;stroke-width:1}
svg.iso .shadows polygon{fill:rgba(40,30,15,.1)}
svg.iso g.bar{transition:transform .22s var(--ease)}
svg.iso g.bar polygon.top{stroke:rgba(255,255,255,.45);stroke-width:.8}
svg.iso g.bar.c{cursor:pointer}
svg.iso g.bar.c:hover{transform:translateY(-7px)}
svg.iso g.bar.c:hover polygon{filter:brightness(1.12) saturate(1.1)}
svg.iso text{font:13px var(--sans);fill:var(--ink2);paint-order:stroke;stroke:#fff;stroke-width:4px}
svg.iso text.cl{fill:var(--muted);font-size:12.5px}
svg.iso .labset{transition:opacity .45s}
.notes{display:flex;flex-wrap:wrap;gap:12px 26px;font-size:14px;margin-top:10px;padding-top:14px;border-top:1px solid var(--line);align-items:flex-start}
.notes:empty{display:none}
.note{flex:1 1 220px}
.note .k{font-size:13px;color:var(--muted)}
.note .t{color:var(--ink2)}
.note .t.big{font:500 30px/1.1 var(--display);letter-spacing:-.03em;color:var(--ink)}
.keyrow{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:13.5px;color:var(--ink2);align-items:center}
.sw{display:inline-block;width:10px;height:10px;border-radius:50%;vertical-align:0;margin-right:6px}
.clist{list-style:none;margin:6px 0 0;padding:0;display:grid;gap:6px}
.clist button{width:100%;text-align:left;border:0;background:var(--red-bg);border-radius:14px;padding:8px 12px;cursor:pointer;font-size:13.5px;color:var(--ink2);
  transition:transform .18s var(--ease),box-shadow .18s}
.clist button b{color:var(--red);font-weight:650}
.clist button:hover{transform:translateX(3px);box-shadow:0 8px 16px -12px rgba(232,67,15,.6)}

/* paper cards */
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(186px,1fr));gap:14px}
.pcard{background:var(--surf);border:0;border-radius:var(--r);padding:22px;cursor:pointer;text-align:left;display:flex;flex-direction:column;gap:4px;
  box-shadow:var(--shc);transition:transform .22s var(--ease),box-shadow .22s}
.pcard:hover{transform:translateY(-4px);box-shadow:var(--sh3)}
.pcard .hd{display:flex;justify-content:space-between;gap:10px;align-items:flex-start}
.pcard .pn{font-size:16px;line-height:1.25;color:var(--ink2)}
.pcard .pid{font-size:12px;color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-top:2px;max-width:22ch}
.pcard .fig{padding-top:22px}
.pcard .cap2{font-size:13px;color:var(--muted)}
.pcard .rs{margin:10px 0 8px}
.pcard .st{display:flex;justify-content:space-between;gap:10px;font-size:13px;color:var(--muted);border-top:1px solid var(--line);padding-top:10px;margin-top:auto}
.pcard .st b{color:var(--ink);font-variant-numeric:tabular-nums}
.dec{font-weight:650;font-size:13.5px}
.dec.r{color:var(--red)} .dec.b{color:var(--blue)}
.sqs{display:flex;gap:3px;flex-wrap:wrap}
.sqs i{width:13px;height:13px;border-radius:4px;cursor:pointer;transition:transform .15s}
.sqs i:hover{transform:translateY(-2px)}

/* honeycomb */
.bands{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(440px,100%),1fr));gap:12px}
.band{display:grid;grid-template-columns:140px minmax(0,1fr);align-items:center;gap:16px;padding:12px 16px;background:var(--surf2);border-radius:16px}
svg.hex{display:block;max-width:100%;height:auto}
.band .bl{font-weight:600;font-size:14px;cursor:pointer}
.band .bl:hover{color:var(--blue)}
.band .bl small{display:block;font-weight:400;color:var(--muted);font-size:13px}
svg.hex polygon.c{cursor:pointer;transition:transform .15s;transform-box:fill-box;transform-origin:center}
svg.hex polygon.c:hover{filter:brightness(1.15);transform:scale(1.18)}

/* labels */
.badge{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;padding:3px 11px 3px 9px;border-radius:999px;white-space:nowrap;border:0}
.badge::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.v-Verified{color:var(--blue);background:var(--blue-bg)}
.v-Contradicted{color:var(--red);background:var(--red-bg)}
.v-Cannot{color:#6f685c;background:var(--grey-bg)}
.sev-critical{color:#fff;background:var(--red)}
.sev-critical::before{background:#fff}
.sev-major{color:var(--red);background:var(--red-bg)}
.sev-minor{color:#6f685c;background:var(--grey-bg)}
.pill{font-size:12.5px;color:var(--muted);background:var(--surf);border:1px solid var(--line2);border-radius:999px;padding:0 9px;white-space:nowrap;display:inline-block;margin:2px 2px 0 0}
.pill.go{cursor:pointer;transition:color .15s,border-color .15s}.pill.go:hover{color:var(--blue);border-color:var(--blue)}

/* dossier sections: rows inside a white card are soft grey tiles */
.card{background:var(--surf2);border:0;border-radius:18px;padding:16px 18px;margin:10px 0}
.claim{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:22px;position:relative;overflow:hidden;padding-left:24px}
.claim::before{content:"";position:absolute;left:9px;top:16px;bottom:16px;width:4px;border-radius:2px;background:var(--lc,var(--grey))}
@container (max-width:860px){.claim{grid-template-columns:1fr}}
.claim .hd{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.claim .id{font:700 14px var(--mono)}
.claim .stmt{font-size:16px;color:var(--ink);margin:0 0 6px}
.claim .rep{font-size:13.5px;color:var(--muted)}
.claim .as{border-left:1px solid var(--line2);padding-left:22px}
@container (max-width:860px){.claim .as{border-left:0;padding-left:0;border-top:1px solid var(--line2);padding-top:12px}}
.claim .rat{color:var(--ink2)}
.ev{margin-top:12px;color:var(--ink2);font-size:14.5px}
.ev .cites{margin-top:6px}
.pill.eff-supports{color:var(--blue);border-color:var(--blue-line)} .pill.eff-contradicts{color:var(--red);border-color:var(--red-line)}
.sumt{margin:0;font-size:16px;color:var(--ink2);max-width:80ch}
.prob{position:relative;overflow:hidden;padding-left:24px}
.prob::before{content:"";position:absolute;left:9px;top:16px;bottom:16px;width:4px;border-radius:2px;background:var(--grey)}
.prob.p-critical::before{background:var(--red)} .prob.p-major::before{background:#ff9a73}
.prob .hd{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
.prob .pt{color:var(--ink2)}
.item{margin-bottom:12px} .item:last-child{margin-bottom:0}
.cols3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}
@container (max-width:900px){.cols3{grid-template-columns:1fr}}
.cols2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
@container (max-width:760px){.cols2{grid-template-columns:1fr}}
.cols2 > .card,.cols3 .card{margin:0 0 10px}
.colh{font-weight:650;display:flex;justify-content:space-between;align-items:center;margin:4px 0 8px}
.kv{display:grid;grid-template-columns:120px minmax(0,1fr);gap:6px 14px;font-size:14.5px}
.kv div:nth-child(odd){color:var(--muted)}
.kv > div{min-width:0;overflow-wrap:anywhere}
@container (max-width:480px){.kv{grid-template-columns:1fr;gap:2px}.kv div:nth-child(even){margin-bottom:10px}}
.cites{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 0}
.cite{display:inline-flex;align-items:center;gap:6px;max-width:100%;border:0;background:var(--blue-bg);color:var(--blue);
  border-radius:999px;padding:3px 11px 3px 9px;font:600 12.5px/1.5 var(--sans);cursor:pointer;
  transition:background .18s,color .18s,transform .18s var(--ease),box-shadow .18s}
.cite::before{content:"";flex:none;width:6px;height:6px;border-radius:50%;background:currentColor;opacity:.75}
.cite span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cite:hover{background:var(--blue);color:#fff;transform:translateY(-1px);box-shadow:0 8px 16px -10px rgba(42,85,229,.7)}
.cite.active{background:var(--red);color:#fff}
.nocite{font-size:13px;color:var(--muted);font-style:italic;margin-top:8px}
/* folded blocks */
details.fold{margin:14px 0 0;border-radius:18px;background:var(--surf2)}
details.fold > summary{list-style:none;cursor:pointer;padding:12px 18px;font-weight:600;display:flex;align-items:center;gap:10px;border-radius:18px;transition:background .2s}
details.fold > summary::-webkit-details-marker{display:none}
details.fold > summary::before{content:"";flex:none;width:7px;height:7px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);
  transform:rotate(-45deg);transition:transform .3s var(--ease);margin:0 2px 0 1px}
details.fold[open] > summary::before{transform:rotate(45deg)}
details.fold > summary:hover{background:var(--surf3)}
details.fold .fb{overflow:hidden}
details.fold .fi{padding:2px 18px 16px}
details.fold .fi .card{background:var(--surf)}
details.fold.acc{background:var(--surf2);border-radius:16px;margin:8px 0 0;box-shadow:inset 3px 0 0 var(--lc,transparent)}
details.fold.acc > summary{display:grid;grid-template-columns:10px minmax(0,1fr);gap:5px 12px;align-items:start;padding:13px 16px;font-weight:500;border-radius:16px}
details.fold.acc > summary::before{margin:8px 0 0}
details.fold.acc > summary:hover{background:var(--surf3)}
.acc .ah{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:14px;font-weight:600;color:var(--ink)}
.acc .ah .id{font:700 13px var(--mono)}
.acc .al{grid-column:2;font-size:14px;line-height:1.5;color:var(--ink2);font-weight:400;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.acc[open] .al{display:block}
details.fold.acc .fi{padding:0 16px 16px 38px}
details.fold.acc .fi .card{background:var(--surf);margin:8px 0 0}
.acc .rep{font-size:13px;color:var(--muted)}
.acc .asl{font:600 11.5px var(--sans);letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin:14px 0 4px}
.acc .rat{color:var(--ink2);font-size:14px}
details.fold.quiet{background:none;margin:6px 0 0}
details.fold.quiet > summary{padding:4px 0;font-weight:500;font-size:13px;color:var(--muted)}
details.fold.quiet > summary:hover{background:none;color:var(--ink)}
details.fold.quiet .fi{padding:0 0 6px}
details.fold.quiet ul{margin:4px 0 0;padding-left:18px}
details.fold.evf{margin-top:12px;border-top:1px dashed var(--line2);border-radius:0;padding-top:4px}
details.fold.evf > summary{font-size:13.5px;color:var(--ink2);font-weight:600}
.effs{display:inline-flex;gap:4px;flex-wrap:wrap}
.effs .pill{margin:0}
details.fold.evf .ev:first-child{margin-top:4px}
.scroll{overflow-x:auto}
table.grid{border-collapse:collapse;width:100%;font-size:14px}
table.grid th,table.grid td{border-bottom:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
table.grid th{font-size:13px;color:var(--muted);font-weight:600}
td.num{font-variant-numeric:tabular-nums;white-space:nowrap}
ol.q{margin:0;padding-left:22px} ol.q li{margin:0 0 12px;color:var(--ink2)}
.footer{color:var(--muted);font-size:13px;margin:30px 4px 0;line-height:1.6}
.warn{background:var(--red-bg)}

/* evidence */
aside .head{position:sticky;top:0;background:rgba(255,255,255,.94);backdrop-filter:blur(8px);border-bottom:1px solid var(--line);padding:16px 20px;z-index:2;display:flex;gap:12px;align-items:flex-start}
aside .head .t{font-weight:650}
aside .head .s{font-size:13px;color:var(--blue);margin-top:2px;overflow-wrap:anywhere}
aside .x{margin-left:auto;border:0;background:var(--surf2);border-radius:50%;width:36px;height:36px;cursor:pointer;font-size:18px;line-height:1;flex:none;transition:transform .18s var(--ease),background .15s}
aside .x:hover{background:var(--surf3);transform:rotate(90deg)}
aside .body{padding:18px 20px}
.quotebox{border-left:3px solid var(--red);background:var(--red-bg);padding:10px 14px;margin:0 0 14px;font-size:14.5px;border-radius:4px 14px 14px 4px}
.pagewrap{position:relative;width:100%;border:1px solid var(--line2);border-radius:14px;overflow:hidden;background:#fff;box-shadow:0 18px 40px -24px rgba(20,18,12,.45)}
.pagewrap img{display:block;width:100%;height:auto}
.hl{position:absolute;background:rgba(232,67,15,.24);mix-blend-mode:multiply;border-radius:2px;outline:1.5px solid rgba(232,67,15,.85);animation:hlpulse 1.3s var(--ease) .45s 2}
@keyframes hlpulse{0%{box-shadow:0 0 0 0 rgba(232,67,15,.55)}100%{box-shadow:0 0 0 16px rgba(232,67,15,0)}}
pre.code{margin:0;font:12.5px/1.6 var(--mono);background:var(--surf2);border-radius:14px;overflow:auto;padding:10px 0}
pre.code .ln{display:block;padding:0 14px;white-space:pre;border-left:3px solid transparent}
pre.code .ln.hit{background:var(--red-bg);border-left-color:var(--red)}
pre.code .n{display:inline-block;width:44px;color:var(--faint);user-select:none}
table.sheet{border-collapse:collapse;font:12.5px var(--mono);width:100%}
table.sheet td,table.sheet th{border:1px solid var(--line);padding:4px 7px;white-space:nowrap;max-width:220px;overflow:hidden;text-overflow:ellipsis}
table.sheet th{background:var(--surf2);color:var(--muted);font-weight:500}
table.sheet tr.hit td{background:var(--red-bg)}
table.sheet td.hitcell{background:var(--red) !important;color:#fff;font-weight:700}

/* tooltip: a dark bubble */
#tip{position:fixed;z-index:50;pointer-events:none;max-width:340px;background:#141414;border-radius:14px;
  padding:10px 13px;font-size:13.5px;color:rgba(255,255,255,.8);box-shadow:0 18px 38px -16px rgba(0,0,0,.55);opacity:0;transform:translateY(4px) scale(.98);
  transition:opacity .12s,transform .16s var(--ease)}
#tip.on{opacity:1;transform:none}
#tip .tt{font-weight:650;color:#fff;margin-bottom:3px;display:flex;align-items:center;gap:6px}
#tip .sw{width:9px;height:9px}

@media (max-width:1000px){
  body{overflow:auto}
  .app{display:block;height:auto}
  main{overflow:visible}
  aside{position:fixed;inset:0 0 0 auto;width:min(560px,94vw);z-index:20;box-shadow:-20px 0 40px rgba(20,18,12,.25)}
  .app:not(.ev) aside{display:none}
  .bar .in{gap:10px}
  .brand span{display:none}
}
@media (prefers-reduced-motion:reduce){*,*::before{transition:none !important;animation:none !important}}
</style>
</head>
<body>
<div class="app" id="app">
  <main id="main" class="tone-g">
    <header class="bar"><div class="in">
      <div class="brand"><div class="mark" aria-hidden="true"><i></i><i class="e"></i><i class="o"></i><i class="e"></i><i></i><i class="e"></i><i></i><i class="e"></i><i></i></div><span id="wordmark"></span></div>
      <nav id="nav"><div class="ind" id="navind"></div><div id="navlist"></div></nav>
      <div class="tools" id="tools"><div class="lang" role="group" aria-label="Language / Idioma"><button data-lang="es">ES</button><button data-lang="en">EN</button></div></div>
    </div></header>
    <div class="top"><section class="hero in">
      <div>
        <div class="kicker" id="kicker"></div>
        <h1 id="title"></h1>
        <div class="slot" id="alerts"></div>
        <div class="acts" id="acts">
          <button class="pbtn sq" data-step="-1" id="prev">&larr;</button>
          <button class="pbtn dark" data-step="1" id="next"><span id="nextname"></span><span aria-hidden="true">&rarr;</span></button>
        </div>
      </div>
      <div class="rec"><div class="glass">
        <div class="cap"><span data-t="rec"></span><span id="pos"></span></div>
        <div id="dec"></div>
        <div id="decsub"></div>
        <div id="decdef"></div>
      </div></div>
    </section></div>
    <div class="wrap in">
      <div class="dash3">
        <div class="colL"><div class="slot" id="sideL"></div></div>
        <div class="colC">
          <div class="notice"><span class="spark"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 3.5 18.5 10l-6 1.6-2.3 6.4z"/><path d="m13 13 5 5"/></svg></span><span><b data-t="tipT"></b><span data-t="tipHint"></span></span></div>
          <section class="cardx" id="stage">
            <div class="ph"><div><h2 id="stageT"></h2><div class="sub" id="stageS"></div></div></div>
            <div class="chart" id="chart"><div class="chartmsg" id="chartmsg"></div></div>
            <div class="lbar" aria-hidden="true"><i class="sv"></i><i class="sx"></i><i class="sc"></i></div>
            <div class="lstats" id="ropanel">
              <span style="--c:var(--blue)"><b id="nV">0</b><span data-t="lV"></span></span>
              <span style="--c:var(--red)"><b id="nX">0</b><span data-t="lX"></span></span>
              <span style="--c:var(--grey)"><b id="nC">0</b><span data-t="lC"></span></span>
            </div>
            <div class="notes slot" id="notes"></div>
          </section>
        </div>
        <div class="colR">
          <section class="cardx"><div class="ph"><div><h2 data-t="roT"></h2><div class="sub" data-t="roS"></div></div></div>
            <div class="hlbox"><span class="spark">✦</span><p class="lede" id="lede"></p></div>
            <div class="ros" id="ros"></div></section>
          <div class="slot" id="sideR"></div>
        </div>
        <div class="slot" id="sideB"></div>
      </div>
      <div class="slot" id="body">
        <div id="bodySum" hidden></div>
        <div id="bodyPaper" hidden>
          <div class="lower">
            <section class="sec"><h2><span class="ix">01</span><span data-t="hGaps"></span><span class="cnt" id="cntGaps"></span></h2>
              <div class="sub" data-t="sGaps"></div><div class="slot" data-slot="probs"></div></section>
            <section class="sec"><h2><span class="ix">02</span><span data-t="hClaims"></span><span class="cnt" id="cntClaims"></span></h2>
              <div class="sub" data-t="sClaims"></div><div class="slot" data-slot="claims"></div></section>
          </div>
          <section class="sec"><h2><span class="ix">03</span><span data-t="hData"></span><span class="cnt" id="cntData"></span></h2>
            <div class="sub" data-t="sData"></div><div class="slot" data-slot="data"></div></section>
          <div class="slot" data-slot="foot"></div>
        </div>
      </div>
    </div>
  </main>
  <aside id="aside"></aside>
</div>
<div id="tip"></div>
<script>
let D = __DATA__;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CITES = [];  // append-only: index -> citation object, so markup built earlier stays valid

// ---- language: Spanish by default, English one click away. The review text itself is the model's, in the paper's language.
const pl = (n, one, many) => `${n} ${n === 1 ? one : many}`;
const I18N = {
  es: {
    brand: "Revisión trazable", doc: n => `Dossiers de revisión · ${n}`,
    hint: `<kbd>←</kbd> <kbd>→</kbd> cambiar de artículo · clic en un bloque o una cita para ver su fuente`,
    rec: "Recomendación", coll: "Colección", papers: "Artículos", prev: "Anterior", nextA: "Siguiente",
    navColl: n => `${pl(n, "artículo", "artículos")} · mapa de afirmaciones`,
    pos: (i, n) => `Artículo ${i} / ${n}`, next: s => `Siguiente: ${s}`, last: "Último artículo",
    lV: "Verificadas", lX: "Contradichas", lC: "No evaluables",
    L: {"Verified": "Verificada", "Contradicted": "Contradicha", "Cannot be assessed": "No evaluable"},
    V: {"Supported": "respaldada", "Partially supported": "respaldada en parte", "Not supported": "no respaldada", "Cannot be assessed": "no evaluable"},
    DEC: {"Accept": "Aceptar", "Minor revision": "Revisión menor", "Major revision": "Revisión mayor", "Reject": "Rechazar"},
    DEF: {"Accept": "Publicable tal como está.",
          "Minor revision": "Publicable tras correcciones pequeñas: aclaraciones o erratas.",
          "Major revision": "Publicable solo tras cambios de fondo: reanalizar, corregir errores o aportar datos que faltan.",
          "Reject": "Los problemas son de fondo: no se recomienda publicarlo."},
    LEV: {"high": "alta", "medium": "media", "low": "baja"}, conf: l => `confianza ${l}`,
    IMP: {"primary": "principal", "secondary": "secundaria"},
    SEV: {"critical": "crítico", "major": "grave", "minor": "menor"},
    EFF: {"supports": "respalda", "contradicts": "contradice", "limits": "limita", "context": "contexto"},
    CAT: {"methods": "Métodos", "statistics": "Estadística", "results": "Resultados", "internal inconsistency": "Inconsistencia interna",
          "data": "Datos", "code": "Código", "figures/tables": "Figuras y tablas", "interpretation/overclaiming": "Interpretación exagerada",
          "correction/erratum": "Corrección o errata"},
    CHK: {"ratio_ci": "razón frente a su intervalo", "p_from_ci": "valor p desde el intervalo", "statcheck": "prueba estadística recalculada",
          "percent": "porcentaje recalculado", "quantifier_vs_count": "cuantificador frente a conteo",
          "abstract_number_unmatched": "número del resumen sin respaldo", "data_value_not_in_paper": "valor de datos ausente del artículo"},
    RO: {q: "Citas", p: "Reproducciones", s: "Tiempo", c: "Costo"},
    rsQ: n => n ? `<span class="dn">${n} rechazadas</span> y quitadas` : `<span class="up">Todas</span> literales`,
    rsP: (f, n) => !n ? "Sin números que reproducir" : f ? `<span class="dn">${f} no coinciden</span> con el artículo` : `<span class="up">Todas coinciden</span> con el artículo`,
    rsS: n => `Para ${pl(n, "artículo", "artículos")}, en paralelo`, rsS1: "Lectura, análisis y verificación",
    rsC: c => c ? "Estimado según los tokens usados" : `<span class="up">Gratis</span> · modelo local`,
    rsNone: "Sin datos de esta ejecución", pcX: "afirmaciones contradichas",
    tipHint: "Haz clic en un bloque o en una cita: se abre la página del PDF con el pasaje resaltado.",
    roT: "La revisión en cifras", roS: "Qué se comprobó y cuánto costó.", colTabs: ["Artículos", "Panorama"],
    pcRow: (x, tt, q) => `${x} de ${tt} contradichas · ${q} citas`, collSub: (n, q) => `${pl(n, "artículo", "artículos")} · ${q} citas verificadas`,
    noOverview: "No hay resumen de la colección en esta ejecución.",
    heatT: "Problemas por categoría", heatS: "Problemas documentados en cada artículo. Color: el más grave.",
    heatNone: "Ningún problema documentado.", probsN: n => pl(n, "problema", "problemas"), boardS: "Las que la revisión contradice, con las citas que lo muestran.",
    kindsS: n => `${n} citas verificadas distintas`, ovS: "Lo que el editor escribe sobre toda la colección.",
    tabsT: ["Conflictos", "Datos compartidos", "Debilidades comunes", "Pruebas que faltan", "Solapamientos"],
    findT: "Hallazgos de la colección", findS: "Conflictos, datos compartidos y debilidades entre artículos, cada uno con sus citas.",
    KIND: {paper: "Texto del artículo", supp: "PDF suplementario", data: "Tabla de datos", repro: "Script o salida de reproducción", other: "Código o texto"},
    ROW: {paper: "Artículo", supp: "Suplemento", data: "Datos", repro: "Reproducción", other: "Otros archivos"},
    page: n => `p. ${n}`, pageW: n => `página ${n}`, stepW: n => `paso ${n}`, sheet: s => `hoja ${s}`, flagged: "señalada",
    nQ: n => pl(n, "cita", "citas"),
    kColl: n => `Colección · ${n}`,
    tColl: (x, tt) => x ? `${x} de ${tt} afirmaciones contradichas` : tt ? "Ninguna afirmación contradicha" : "No se evaluaron afirmaciones",
    tCollSoft: n => `en ${pl(n, "artículo", "artículos")}`,
    ledeColl: (cit, rej, s, c) => `${cit} citas comprobadas palabra por palabra contra los archivos fuente${rej ? `; ${rej} rechazadas` : ", ninguna rechazada"}.` +
                                  (s != null ? ` Revisión completa en ${s} s por unos $${c}.` : ""),
    decColl: (k, n, o) => `Recomendación para ${k} de ${pl(n, "artículo", "artículos")}${o ? "; " + o : ""}`,
    stColl: "Mapa de afirmaciones", ssColl: "Un bloque por afirmación. Altura: citas verificadas que la sostienen. Color: su etiqueta.",
    emptyColl: "No se extrajeron afirmaciones de ningún artículo; la página de cada uno explica por qué.",
    contra: "Afirmaciones contradichas", none: "Ninguna",
    tipClaim: (s, id, l, q) => `${s} · ${id} · ${l} · ${pl(q, "cita", "citas")}`,
    kPaper: (i, n) => `Artículo ${i} de ${n}`,
    tPaper: (x, tt) => x ? `${x} de ${tt} afirmaciones contradichas` : tt ? "ninguna afirmación contradicha" : "no se evaluaron afirmaciones",
    ledePaper: (nv, nr, maj) => (nr ? `${nv} de ${nr} reproducciones coinciden con el artículo. ` : "") +
                                (maj ? `${pl(maj, "problema grave documentado", "problemas graves documentados")}, cada uno con su fuente.` : "Ningún problema grave documentado."),
    errPipe: "Error del proceso:", warn: "Aviso:",
    stPaper: "Horizonte de evidencia",
    ssPaper: "Un bloque por página, hoja de datos o paso de reproducción. Altura: citas verificadas. Naranja: lo cita un problema o una evidencia en contra.",
    emptyPaper: "Este artículo no tiene citas verificadas, así que no hay horizonte que dibujar.",
    distinct: "Citas distintas verificadas", flaggedLoc: "Ubicaciones señaladas", key17: "de 1 a 7+ citas", keyFlag: "señaladas",
    evid: "Evidencia", hSum: "Resumen", hClaims: "Afirmaciones principales",
    sClaims: "Cada afirmación con su etiqueta y la evidencia que la sostiene. Cada cita abre la página o la celda de donde sale.",
    hData: "Datos y código", sData: "Análisis repetidos en Python con los archivos entregados; cada script y su salida quedan guardados.",
    hGaps: "Problemas detectados", sGaps: "Documentados en el artículo, del más grave al menos grave.",
    hQ: "Preguntas para los autores", hRec: "Recomendación",
    study: ["Diseño", "Muestra", "Fuentes de datos"], reported: "Reportado", noAssess: "Sin evaluación.", noClaims: "No se extrajeron afirmaciones.",
    dcc: {verified: "Reproducido", failed: "No coincide o falló", not_run: "No se pudo ejecutar"}, noneShort: "Ninguno.",
    repVs: (a, b) => `reportado <code>${a}</code> · reproducido <code>${b}</code>`,
    scripts: "Scripts de reproducción", stepH: ["Paso", "Propósito", "Script"], error: "error",
    noneDoc: "No se documentaron problemas.", affects: s => `afecta a ${s}`,
    autoChecks: "Chequeos numéricos automáticos", missing: "Información que falta", why: "Por qué importa:",
    noneQ: "Ninguna.",
    foot: (ok, bad) => `${ok} citas verificadas palabra por palabra contra los archivos fuente; ${bad} rechazadas y eliminadas. Los números de página son índices del PDF.`,
    runLine: (s, c, m) => `Ejecución: ${s} s · costo estimado $${c}${m ? " · " + m : ""}`,
    ppNotes: "Ajustes deterministas aplicados después del modelo",
    noCite: "Sin ubicación verificable",
    cb01: "Qué muestra la colección", cb02: "Artículos", cb03: "De dónde salen las citas",
    cb03s: "Un hexágono por cita verificada distinta, según el tipo de archivo donde se encontró.",
    cb04: "En toda la colección",
    boxes: ["Hallazgos en conflicto entre artículos", "Estudios que comparten datos o recursos", "Debilidades comunes", "Evidencia adicional necesaria"],
    noneId: "No se identificó ninguno.", overlap: "Coincidencias por hash de archivo, nombre de cohorte e ID de acceso",
    noOverlap: "Ningún archivo de datos, cohorte o ID de acceso aparece en más de un artículo.",
    cardCounts: (v, x, c) => `${v} verificadas · ${x} contradichas · ${c} no evaluables`,
    cardQ: "citas", cardMaj: n => n === 1 ? "problema grave" : "problemas graves",
    distinctQ: n => pl(n, "cita distinta", "citas distintas"),
    runColl: (s, c, n, m) => `Ejecución: ${s} s · costo estimado $${c} · ${pl(n, "artículo", "artículos")}${m ? " · " + m : ""}`,
    noPreview: e => `Vista previa no disponible${e ? ` (${e})` : ""}.`,
    noRects: "El pasaje se verificó en el texto de la página, pero su posición exacta no se pudo dibujar sobre la imagen.",
    sheetInfo: (s, n) => `Hoja '${s}', ${n} filas`, closeEv: "Cerrar la evidencia",
    tipT: "Todo es trazable", more: "Leer más", less: "Leer menos", studyF: "Diseño, muestra y fuentes de datos", assess: "Evaluación",
    qS: "Lo que el revisor pide aclarar, cada pregunta con la página que la motiva.",
    jT: "Recorrido de la revisión", jS: n => n === 1 ? "El artículo se revisa y después se escribe el resumen." : `Los ${n} artículos se revisan en paralelo; al final se escribe el resumen de la colección.`,
    jP: "Artículos", jC: "Afirmaciones", jQ: "Citas verificadas", jSum: "Resumen de la colección", jNone: "Esta ejecución no guardó tiempos."
  },
  en: {
    brand: "TRACEABLE REVIEW", doc: n => `Review dossiers · ${n}`,
    hint: `<kbd>←</kbd> <kbd>→</kbd> switch paper · click a block or a citation to open its source`,
    rec: "Recommendation", coll: "Collection", papers: "Papers", prev: "Previous", nextA: "Next",
    navColl: n => `${pl(n, "paper", "papers")} · claim landscape`,
    pos: (i, n) => `Paper ${i} / ${n}`, next: s => `Next: ${s}`, last: "Last paper",
    lV: "Verified", lX: "Contradicted", lC: "Cannot be assessed",
    L: {"Verified": "Verified", "Contradicted": "Contradicted", "Cannot be assessed": "Cannot be assessed"},
    V: {"Supported": "supported", "Partially supported": "partially supported", "Not supported": "not supported", "Cannot be assessed": "cannot be assessed"},
    DEC: {"Accept": "Accept", "Minor revision": "Minor revision", "Major revision": "Major revision", "Reject": "Reject"},
    DEF: {"Accept": "Publishable as it stands.",
          "Minor revision": "Publishable after small fixes: clarifications or typos.",
          "Major revision": "Publishable only after substantial changes: re-analysis, fixing errors or supplying missing data.",
          "Reject": "The problems are fundamental: not recommended for publication."},
    LEV: {"high": "high", "medium": "medium", "low": "low"}, conf: l => `${l} confidence`,
    IMP: {"primary": "primary", "secondary": "secondary"},
    SEV: {"critical": "critical", "major": "major", "minor": "minor"},
    EFF: {"supports": "supports", "contradicts": "contradicts", "limits": "limits", "context": "context"},
    CAT: {"methods": "Methods", "statistics": "Statistics", "results": "Results", "internal inconsistency": "Internal inconsistency",
          "data": "Data", "code": "Code", "figures/tables": "Figures and tables", "interpretation/overclaiming": "Interpretation / overclaiming",
          "correction/erratum": "Correction or erratum"},
    CHK: {"ratio_ci": "ratio vs its interval", "p_from_ci": "p-value from the interval", "statcheck": "test statistic recomputed",
          "percent": "percentage recomputed", "quantifier_vs_count": "quantifier vs count",
          "abstract_number_unmatched": "abstract number without support", "data_value_not_in_paper": "data value absent from the paper"},
    RO: {q: "Quotes", p: "Reproductions", s: "Time", c: "Cost"},
    rsQ: n => n ? `<span class="dn">${n} rejected</span> and removed` : `<span class="up">All</span> verbatim`,
    rsP: (f, n) => !n ? "No numbers to reproduce" : f ? `<span class="dn">${f} do not match</span> the paper` : `<span class="up">All match</span> the paper`,
    rsS: n => `For ${pl(n, "paper", "papers")}, in parallel`, rsS1: "Reading, analysis and verification",
    rsC: c => c ? "Estimated from the tokens used" : `<span class="up">Free</span> · local model`,
    rsNone: "No data for this run", pcX: "claims contradicted",
    tipHint: "Click a block or a quote: the PDF page opens with the passage highlighted.",
    roT: "The review in figures", roS: "What was checked and what it cost.", colTabs: ["Papers", "Overview"],
    pcRow: (x, tt, q) => `${x} of ${tt} contradicted · ${q} quotes`, collSub: (n, q) => `${pl(n, "paper", "papers")} · ${q} verified quotes`,
    noOverview: "This run has no collection summary.",
    heatT: "Problems by category", heatS: "Documented problems in each paper. Colour: the most severe.",
    heatNone: "No documented problem.", probsN: n => pl(n, "problem", "problems"), boardS: "The claims the review contradicts, with the quotes that show it.",
    kindsS: n => `${n} distinct verified quotes`, ovS: "What the editor writes about the whole collection.",
    tabsT: ["Conflicts", "Shared data", "Common weaknesses", "Evidence needed", "Overlaps"],
    findT: "Collection findings", findS: "Conflicts, shared data and weaknesses across papers, each with its quotes.",
    KIND: {paper: "Paper text", supp: "Supplementary PDF", data: "Data table", repro: "Reproduction script or output", other: "Code or text file"},
    ROW: {paper: "Paper", supp: "Supplement", data: "Data", repro: "Reproduction", other: "Other files"},
    page: n => `p. ${n}`, pageW: n => `page ${n}`, stepW: n => `step ${n}`, sheet: s => `sheet ${s}`, flagged: "flagged",
    nQ: n => pl(n, "quote", "quotes"),
    kColl: n => `Collection · ${n}`,
    tColl: (x, tt) => x ? `${x} of ${tt} claims contradicted` : tt ? "No claim contradicted" : "No claims assessed",
    tCollSoft: n => `across ${pl(n, "paper", "papers")}`,
    ledeColl: (cit, rej, s, c) => `${cit} quotes checked word for word against the source files${rej ? `; ${rej} rejected` : ", none rejected"}.` +
                                  (s != null ? ` Reviewed in ${s} s for about $${c}.` : ""),
    decColl: (k, n, o) => `Recommendation for ${k} of ${pl(n, "paper", "papers")}${o ? "; " + o : ""}`,
    stColl: "Claim landscape", ssColl: "One block per claim. Height: verified quotes behind its assessment. Colour: its label.",
    emptyColl: "No claims were extracted from any paper; each paper's page says why.",
    contra: "Contradicted claims", none: "None",
    tipClaim: (s, id, l, q) => `${s} · ${id} · ${l} · ${pl(q, "quote", "quotes")}`,
    kPaper: (i, n) => `Paper ${i} of ${n}`,
    tPaper: (x, tt) => x ? `${x} of ${tt} claims contradicted` : tt ? "no claim contradicted" : "no claims assessed",
    ledePaper: (nv, nr, maj) => (nr ? `${nv} of ${nr} reproductions matched the paper. ` : "") +
                                (maj ? `${pl(maj, "major problem", "major problems")} documented, each with its source.` : "No major problem documented."),
    errPipe: "Pipeline error:", warn: "Warning:",
    stPaper: "Evidence skyline",
    ssPaper: "One block per page, data sheet or reproduction step. Height: verified quotes. Orange: cited by a problem or by contradicting evidence.",
    emptyPaper: "No verified quote for this paper, so there is no evidence skyline to draw.",
    distinct: "Distinct quotes verified", flaggedLoc: "Flagged locations", key17: "1 to 7+ quotes", keyFlag: "flagged",
    evid: "Evidence", hSum: "Summary", hClaims: "Main claims",
    sClaims: "Each claim with its label and the evidence behind it. Every citation opens the page or cell it comes from.",
    hData: "Data and code", sData: "Analyses re-run in Python from the supplied files; every script and its output is saved.",
    hGaps: "Problems found", sGaps: "Documented in the paper, most serious first.",
    hQ: "Questions for the authors", hRec: "Recommendation",
    study: ["Design", "Sample", "Data sources"], reported: "Reported", noAssess: "No assessment.", noClaims: "No claims were extracted.",
    dcc: {verified: "Reproduced", failed: "Mismatched or failed", not_run: "Could not be run"}, noneShort: "None.",
    repVs: (a, b) => `reported <code>${a}</code> · reproduced <code>${b}</code>`,
    scripts: "Reproduction scripts", stepH: ["Step", "Purpose", "Script"], error: "error",
    noneDoc: "None documented.", affects: s => `affects ${s}`,
    autoChecks: "Automated numeric checks", missing: "Missing information", why: "Why it matters:",
    noneQ: "None.",
    foot: (ok, bad) => `${ok} citations verified word for word against the source files; ${bad} rejected and removed. Page numbers are PDF page indices.`,
    runLine: (s, c, m) => `Run: ${s} s · estimated $${c}${m ? " · " + m : ""}`,
    ppNotes: "Deterministic adjustments made after the model",
    noCite: "No verifiable source location",
    cb01: "What the collection shows", cb02: "Papers", cb03: "Where the quotes come from",
    cb03s: "One hexagon per distinct verified quote, by the kind of file it was found in.",
    cb04: "Across the collection",
    boxes: ["Conflicting findings across papers", "Studies that share data or resources", "Common weaknesses", "Further evidence needed"],
    noneId: "None identified.", overlap: "Overlap detection by file hash, cohort name and accession ID",
    noOverlap: "No data file, cohort name or accession ID appears in more than one paper.",
    cardCounts: (v, x, c) => `${v} verified · ${x} contradicted · ${c} cannot be assessed`,
    cardQ: "quotes", cardMaj: n => n === 1 ? "major problem" : "major problems",
    distinctQ: n => pl(n, "distinct quote", "distinct quotes"),
    runColl: (s, c, n, m) => `Run: ${s} s · estimated cost $${c} · ${pl(n, "paper", "papers")}${m ? " · " + m : ""}`,
    noPreview: e => `Source preview not available${e ? ` (${e})` : ""}.`,
    noRects: "The passage was verified in the page text, but its exact position could not be drawn on the image.",
    sheetInfo: (s, n) => `Sheet '${s}', ${n} rows`, closeEv: "Close the evidence",
    tipT: "Everything is traceable", more: "Read more", less: "Show less", studyF: "Design, sample and data sources", assess: "Assessment",
    qS: "What the referee asks the authors to clarify, each with the page behind it.",
    jT: "How the review ran", jS: n => n === 1 ? "The paper is reviewed, then the summary is written." : `The ${n} papers are reviewed in parallel; the collection summary is written last.`,
    jP: "Papers", jC: "Claims", jQ: "Verified quotes", jSum: "Collection summary", jNone: "This run kept no timings."
  }
};
const LANGS = Object.keys(I18N);
let LANG = (() => {
  const q = new URLSearchParams(location.search).get("lang"); let s = null;
  try { s = localStorage.getItem("lang"); } catch (e) {}
  return LANGS.includes(q) ? q : LANGS.includes(s) ? s : "es";
})();
const t = (k, ...a) => { const v = I18N[LANG][k]; return typeof v === "function" ? v(...a) : v; };
const tm = (map, v) => { const m = I18N[LANG][map] || {}, s = String(v ?? ""); return m[s] ?? m[s.toLowerCase()] ?? s; };

const RUBRIC = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"};
const label = e => (e && (e.label || RUBRIC[e.verdict] || e.verdict)) || "";  // rubric label (pipeline.assign_rubric_labels)
// dossiers written before the rubric labels existed get them here, by the pipeline's own deterministic rule: a partly
// supported claim is Contradicted only when cited evidence contradicts it, a reproduction of it failed, a critical
// problem is tied to it or the second referee found a problem that contradicts it; otherwise Verified
function fillLabels(data){
  for (const d of data.dossiers || []){
    const r = d.review || {}, ev = r.evidence_check || [];
    if (!ev.length || ev.some(e => e.label)) continue;
    const probs = r.documented_problems || [];
    const critical = new Set(probs.filter(p => p.severity === "critical").flatMap(p => p.claim_ids || []));
    const referee = new Set(probs.filter(p => p.severity === "major" || p.severity === "critical").flatMap(p => p.contradicts_claims || []));
    const failed = new Set(((r.data_code_check || {}).failed || []).flatMap(x => x.claim_ids || []));
    for (const e of ev) if (e.verdict === "Partially supported"){
      const c = e.claim_id;
      e.label = (e.evidence || []).some(x => x.effect === "contradicts") || failed.has(c) || critical.has(c) || referee.has(c) ? "Contradicted" : "Verified";
    }
  }
  return data;
}
fillLabels(D);
const LCOL = {"Verified": "#2a55e5", "Contradicted": "#f0471a", "Cannot be assessed": "#c8c0b1"};
const lcol = l => LCOL[l] || LCOL["Cannot be assessed"];
const vclass = v => "v-" + String(v || "").split(" ")[0];
const decT = d => d && d !== "-" ? tm("DEC", d) : "-";
const badge = e => { const l = label(e) || "Cannot be assessed", v = (e && e.verdict) || "";
  const tip = [v && RUBRIC[v] !== l ? tm("V", v) : "", e && e.confidence ? t("conf", tm("LEV", e.confidence)) : "", (e && e.label_basis) || ""].filter(Boolean).join(" · ");
  return `<span class="badge ${vclass(l)}" title="${esc(tip)}">${esc(tm("L", l))}</span>`; };
const sev = s => `<span class="badge sev-${esc(s)}">${esc(tm("SEV", s))}</span>`;
const hot = d => /reject|major/i.test(d || "");
const short = d => { const p = d.paper_id.replace(/^\d+[_ -]*/, "").split(/[_ ]+/); return (p.slice(0, 2).join(" ") || d.paper_id); };
const shortId = pid => { const d = D.dossiers.find(x => x.paper_id === pid); return d ? short(d) : pid; };
const attrStr = o => Object.entries(o || {}).map(([k, v]) => `${k}="${esc(v)}"`).join(" ");
const models = u => Object.entries(u || {}).map(([m, n]) => m + " ×" + n).join(", ");
// a block that opens smoothly (sections that are useful but not needed at first sight)
const fold = (head, body, cls = "") => `<details class="fold ${cls}"><summary>${head}</summary><div class="fb"><div class="fi">${body}</div></div></details>`;
// a row that shows its head and first two lines, and opens in place
const acc = (head, line, body, id = "", c = "") => `<details class="fold acc"${id ? ` id="${esc(id)}"` : ""}${c ? ` style="--lc:${c}"` : ""}><summary>` +
  `<span class="ah">${head}</span><span class="al">${line}</span></summary><div class="fb"><div class="fi">${body}</div></div></details>`;
const clampText = (s, n) => s ? `<div class="clamp" style="--l:${n}"><p class="sumt sm">${esc(s)}</p></div>` +
  (String(s).length > n * 46 ? `<button class="more" data-more>${esc(t("more"))}</button>` : "") : "";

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

// a text block whose content is replaced in place: it fades and settles (opacity and transform only: no blur, no layout)
function swapText(el, html, delay = 0){
  if (el._h === html) return; el._h = html; el.innerHTML = html;
  if (REDUCED) return;
  if (el._sw) el._sw.cancel();
  el._sw = el.animate([{opacity: 0, transform: "translateY(6px)"}, {opacity: 1, transform: "none"}],
                      {duration: 380, delay, easing: EASE_CSS, fill: "backwards"});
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
      const a = el.animate([{height: h0[i] + "px"}, {height: h1[i] + "px"}], {duration: Math.min(820, 380 + Math.abs(h1[i] - h0[i]) * .15), easing: EASE_CSS});
      a.onfinish = a.oncancel = () => { el.style.overflow = ""; };
      el._anims.push(a);
    }
    el._anims.push(el.animate([{opacity: 0, transform: "translateY(8px)"}, {opacity: 1, transform: "none"}], {duration: 400, delay, easing: EASE_CSS, fill: "backwards"}));
  });
}
// FLIP: sections below a change glide to their new place instead of jumping; a newer switch replaces a running glide
const flipFirst = els => els.map(e => { if (e._flip){ e._flip.cancel(); e._flip = null; } return [e, e.getBoundingClientRect().top]; });
function flipPlay(first){
  if (REDUCED) return;
  for (const [e, y0] of first){ const dy = y0 - e.getBoundingClientRect().top;
    if (Math.abs(dy) > 2) e._flip = e.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], {duration: 560, easing: EASE_CSS}); }
}
function tnum(el, to){
  const from = +(el.dataset.n || 0); el.dataset.n = to; cancelAnimationFrame(el._raf);
  if (REDUCED || from === to){ el.textContent = to; return; }
  const t0 = performance.now(), step = now => { const p = Math.min(1, (now - t0) / 700);
    el.textContent = Math.round(from + (to - from) * OUT(p)); if (p < 1) el._raf = requestAnimationFrame(step); };
  el._raf = requestAnimationFrame(step);
}
function toggleFold(dt){
  const body = dt.querySelector(".fb");
  if (dt._a){ dt._a.cancel(); dt._a = null; }
  if (REDUCED){ dt.open = !dt.open; return; }
  const opening = !dt.open;
  if (opening) dt.open = true;
  const h = body.scrollHeight;
  const a = dt._a = body.animate(opening ? [{height: "0px", opacity: 0}, {height: h + "px", opacity: 1}] : [{height: h + "px", opacity: 1}, {height: "0px", opacity: 0}],
                                 {duration: Math.min(560, 240 + h * .2), easing: EASE_CSS});
  a.onfinish = () => { dt._a = null; if (!opening) dt.open = false; };
}

// ---- figures: big numbers whose secondary part (decimals, "/ total", units) is set lighter
function figHTML(str){
  const m = /^(\$?-?[\d,]+)(.*)$/.exec(str);
  return m ? esc(m[1]) + (m[2] ? `<span class="lt">${esc(m[2].replace(/^\//, " / "))}</span>` : "") : esc(str);
}
function setFig(el, str){
  str = String(str ?? "");
  if (el._str === str) return;
  el._str = str; el.innerHTML = figHTML(str); el.setAttribute("aria-label", str);
}
const ICON = {
  q: '<svg viewBox="0 0 24 24"><path d="M6 7h4v4c0 3-1.3 5-4 6M14 7h4v4c0 3-1.3 5-4 6"/></svg>',
  p: '<svg viewBox="0 0 24 24"><path d="M20 12a8 8 0 1 1-2.4-5.7M20 4v5h-5"/><path d="m8.5 12 2.4 2.4 4.6-4.8"/></svg>',
  s: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><path d="M12 8v4.2l2.8 1.8"/></svg>',
  c: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><path d="M14.6 9.4c-.5-.9-1.5-1.4-2.6-1.4-1.5 0-2.6.8-2.6 2s1 1.7 2.6 2 2.6.9 2.6 2.1-1.1 2-2.6 2c-1.2 0-2.2-.5-2.7-1.5M12 6.4V8M12 16v1.6"/></svg>',
  doc: '<svg viewBox="0 0 24 24"><path d="M7 3h7l4 4v14H7z"/><path d="M14 3v4h4M10 12h5M10 16h5"/></svg>',
};
// a number on an LED display rolls from its old value to the new one
function roll(el, to, fmt){
  cancelAnimationFrame(el._raf);
  if (to == null){ el._num = null; setFig(el, "–"); return; }
  const from = el._num && el._num.length === to.length ? el._num : to.map(() => 0);
  el._num = to;
  if (REDUCED || from.every((v, i) => v === to[i])){ setFig(el, fmt(to)); return; }
  const t0 = performance.now(), step = now => { const p = Math.min(1, (now - t0) / 900), e = OUT(p);
    setFig(el, fmt(p < 1 ? from.map((v, i) => v + (to[i] - v) * e) : to));
    if (p < 1) el._raf = requestAnimationFrame(step); };
  el._raf = requestAnimationFrame(step);
}

// ---- citations: a compact chip per citation (its place in the source); the quote shows on hover and in the evidence column
function key(c){ return `${c.paper_id||""}|${c.source||""}|${c.page||0}|${c.quote||""}`; }
function locText(c){
  const p = [c.source];
  if (c.page) p.push(t("page", c.page));
  if (c.locator) p.push(c.locator);
  return p.filter(Boolean).join(" · ");
}
const MAINPDF = {};
function mainPdf(pid){  // the paper's own PDF: the most cited one (paper.pdf first)
  if (pid in MAINPDF) return MAINPDF[pid];
  const d = D.dossiers.find(x => x.paper_id === pid), n = {};
  if (d) for (const c of allCites({claims: d.claims, review: d.review}, [])) if (/\.pdf$/i.test(c.source || "")) n[c.source] = (n[c.source] || 0) + 1;
  return MAINPDF[pid] = Object.keys(n).sort((a, b) => (b === "paper.pdf") - (a === "paper.pdf") || n[b] - n[a])[0] || null;
}
function locShort(c){
  const src = c.source || "", base = src.split("/").pop(), parts = [];
  if (!(src === mainPdf(c.paper_id))) parts.push(base);
  if (c.page) parts.push(t("page", c.page));
  else if (c.locator) parts.push(c.locator);
  return parts.join(" · ") || base;
}
function citeList(cs, showPid, quiet){
  if (!cs || !cs.length) return quiet ? "" : `<div class="nocite">${t("noCite")}</div>`;
  return `<div class="cites">` + cs.map(c => {
    const i = CITES.push(c) - 1;
    return `<button class="cite" data-i="${i}" data-tipc="${i}"><span>${showPid ? esc(shortId(c.paper_id)) + " · " : ""}${esc(locShort(c))}</span></button>`;
  }).join("") + `</div>`;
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
const KINDS = [["paper", "#2a55e5"], ["supp", "#8fa9f6"], ["data", "#14318f"], ["repro", "#f0a23a"], ["other", "#a99f8e"]];
const KCOL = Object.fromEntries(KINDS);
function paperCites(d){
  const cs = uniq(allCites({claims: d.claims, review: d.review, automated_checks: (d.automated_checks || []).map(a => a.citation)}, []));
  const main = mainPdf(d.paper_id);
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
const FLOOR = "#eceef3";
class Iso {
  constructor(host){
    this.host = host; this.W = Math.floor(host.clientWidth) || 800;
    this.svg = sv("svg", {class: "iso", role: "img"}, host);
    this.gFloor = sv("g", {}, this.svg);
    this.gShadow = sv("g", {class: "shadows"}, this.svg);  // flat translucent shadows: a blur filter would repaint every frame of a morph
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
      setTimeout(() => { g.style.opacity = 1; }, REDUCED ? 0 : 240);
    }
    this.t0 = performance.now(); this.dur = REDUCED ? 0 : 820; this.spread = REDUCED ? 0 : 300;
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
    return `<i style="background:${lcol(l)}" data-claim="${esc(c.id)}" data-pid="${esc(d.paper_id)}" data-tip="${esc(c.id + " · " + tm("L", l))}" data-tipb="${esc(c.statement || "")}"></i>`; }).join("") + `</span>`;
}

// ---- the two data sets the mold shows: the collection and one paper
let ORDER = ["summary", ...D.dossiers.map(d => d.paper_id)];
let RUN = (D.run || {}).run || (D.collection || {}).run || {};
// the demo launcher (launcher.py) runs reviews inside this page: while one runs, LIVE = {model(), el} replaces the
// collection view (its readouts, chart and an element of its own); LANG_HOOKS redraw its labels on a language switch
let LIVE = null;
const LANG_HOOKS = [];
const usd = a => "$" + a[0].toFixed(2), int = a => String(Math.round(a[0])), frac = a => Math.round(a[0]) + "/" + Math.round(a[1]);
const dur = a => { const s = Math.round(a[0]), m = Math.floor(s / 60); return m ? `${m}m ${String(s % 60).padStart(2, "0")}s` : `${s}s`; };
const READOUTS = [["q", int], ["p", frac], ["s", dur], ["c", usd]];

function landscape(){
  const cells = [], contra = []; let cols = 0;
  D.dossiers.forEach((d, r) => {
    const ev = evMap(d); cols = Math.max(cols, (d.claims || []).length);
    (d.claims || []).forEach((cl, c) => {
      const l = label(ev[cl.id]) || "Cannot be assessed", q = claimQuotes(d, cl.id).length;
      if (l === "Contradicted") contra.push({d, cl});
      cells.push({r, c, v: q, color: lcol(l), attrs: {"data-claim": cl.id, "data-pid": d.paper_id,
        "data-tip": t("tipClaim", short(d), cl.id, tm("L", l), q), "data-tipb": cl.statement || ""}});
    });
  });
  D.dossiers.forEach((d, r) => { for (let c = (d.claims || []).length; c < cols; c++) cells.push({r, c, v: 0}); });
  const spec = {rows: D.dossiers.map(short), cols, cells, colLabels: [...Array(cols).keys()].map(i => "C" + (i + 1)), maxTw: 96, maxH: 230,
                aria: t("stColl") + ". " + t("ssColl")};
  const notes = `<div class="note"><div class="k">${esc(t("contra"))}</div>${contra.length ? `<ul class="clist">` + contra.map(x =>
        `<li><button data-claim="${esc(x.cl.id)}" data-pid="${esc(x.d.paper_id)}"><b>${esc(short(x.d))} ${esc(x.cl.id)}</b> ${esc((x.cl.statement || "").slice(0, 90))}${(x.cl.statement || "").length > 90 ? "…" : ""}</button></li>`).join("") + `</ul>`
        : `<div class="t">${esc(t("none"))}</div>`}</div>`;
  return {spec, notes, cols};
}

function skyline(d){
  // rows: the paper's pages (back, the tallest), supplementary PDF pages, data tables, reproduction steps, other files (front)
  const cs = paperCites(d), flag = flaggedKeys(d), ROW = t("ROW");
  const groups = Object.fromEntries(KINDS.map(k => [k[0], new Map()]));
  const mainSrc = mainPdf(d.paper_id);
  let N = 0;
  if (mainSrc) for (const [k, p] of Object.entries(D.pages || {})) if (k.startsWith(d.paper_id + "|" + mainSrc + "|")) N = Math.max(N, p.n || 0);
  N = Math.max(N, ...cs.filter(c => c._k === "paper").map(c => c.page || 0), 0);
  for (let p = 1; p <= N; p++) groups.paper.set("p" + p, {lab: t("pageW", p), cs: []});
  for (const s of (d.reproduction_steps || [])) groups.repro.set("s" + (+s.step), {lab: t("stepW", s.step), cs: []});
  for (const c of cs){
    let k, lab;
    if (c._k === "paper"){ k = "p" + (c.page || 1); lab = t("pageW", c.page || 1); }
    else if (c._k === "supp"){ k = c.source + "|" + (c.page || 0); lab = c.source.split("/").pop() + " " + t("page", c.page || ""); }
    else if (c._k === "data"){ const m = /sheet\s*['"]?([^'",]+)/i.exec(c.locator || ""); k = c.source + "|" + (m ? m[1].trim() : ""); lab = c.source.split("/").pop() + (m ? ", " + t("sheet", m[1].trim()) : ""); }
    else if (c._k === "repro"){ const m = /step_(\d+)/.exec(c.source); k = m ? "s" + (+m[1]) : c.source; lab = m ? t("stepW", +m[1]) : c.source; }
    else { k = c.source; lab = c.source.split("/").pop(); }
    const g = groups[c._k]; if (!g.has(k)) g.set(k, {lab, cs: []}); g.get(k).cs.push(c);
  }
  const RB = ["#b9cafb", "#7d9cf3", "#3d63ea", "#1d3fc2"], RO = ["#ffc2ab", "#ff8a5c", "#f0471a", "#c2330c"];
  const lv = v => v === 1 ? 0 : v <= 3 ? 1 : v <= 6 ? 2 : 3;
  const kinds = ["paper", "supp", "data", "repro", "other"].filter(k => groups[k].size);  // back to front
  let cols = 0, flagged = 0; const cells = [];
  kinds.forEach((k, r) => {
    [...groups[k].values()].forEach((g, c) => {
      const v = g.cs.length, fl = g.cs.some(x => flag.has(key(x)));
      if (fl) flagged++;
      cells.push({r, c, v, color: v ? (fl ? RO : RB)[lv(v)] : null,
        attrs: v ? {"data-i": CITES.push(g.cs[0]) - 1, "data-tip": `${ROW[k]}, ${g.lab} · ${t("nQ", v)}${fl ? " · " + t("flagged") : ""}`,
                    "data-tipb": (g.cs[0].quote || "").slice(0, 170)} : null});
    });
    cols = Math.max(cols, groups[k].size);
  });
  kinds.forEach((k, r) => { for (let c = groups[k].size; c < cols; c++) cells.push({r, c, v: 0}); });
  const colLabels = [...Array(cols).keys()].map(c => groups.paper.size && c < groups.paper.size && (c === 0 || (c + 1) % (cols > 16 ? 5 : 2) === 0) ? String(c + 1) : "");
  return {spec: {rows: kinds.map(k => ROW[k]), cols, cells, colLabels, maxTw: 84, maxH: 200, aria: t("stPaper") + ". " + t("ssPaper")},
          flagged, total: cs.length, RB, RO};
}

function summaryModel(){
  const n = D.dossiers.length;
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
  const others = Object.entries(decs).filter(e => e[0] !== top[0]).map(([k, m]) => `${m} ${decT(k).toLowerCase()}`).join(", ");
  const L = landscape();
  return {
    kicker: esc(t("kColl", D.collection_name)),
    title: `${esc(t("tColl", tot.X, tot.T))}<span class="soft">${esc(t("tCollSoft", n))}</span>`,
    lede: esc(t("ledeColl", tot.cit, tot.rej, fresh ? Math.round(RUN.seconds) : null, Number(RUN.cost_usd || 0).toFixed(2))),
    alerts: "",
    decision: top[0], decsub: esc(t("decColl", top[1], n, others)),
    ro: {q: [tot.cit], p: tot.nv + tot.nf ? [tot.nv, tot.nv + tot.nf] : null,
         s: fresh ? [Math.round(RUN.seconds)] : null, c: fresh ? [Number(RUN.cost_usd || 0)] : null},
    ring: {q: tot.cit + tot.rej ? 100 * tot.cit / (tot.cit + tot.rej) : null, p: tot.nv + tot.nf ? 100 * tot.nv / (tot.nv + tot.nf) : null},
    rs: {q: t("rsQ", tot.rej), p: t("rsP", tot.nf, tot.nv + tot.nf), s: fresh ? t("rsS", n) : t("rsNone"),
         c: fresh ? t("rsC", Number(RUN.cost_usd || 0)) : t("rsNone")},
    lab: [tot.V, tot.X, tot.C],
    stageT: t("stColl"), stageS: t("ssColl"),
    spec: L.spec, notes: "",
    empty: L.cols ? "" : t("emptyColl")
  };
}
function paperModel(d){
  const r = d.review || {}, rec = r.recommendation || {}, c = counts(d), run = d.run || {};
  const dcc = r.data_code_check || {}, nv = (dcc.verified || []).length, nf = (dcc.failed || []).length;
  const major = (r.documented_problems || []).filter(p => p.severity !== "minor").length;
  const sk = skyline(d), cost = (run.usage || {}).cost_usd;
  const notes = `<div class="note"><div class="k">${esc(t("distinct"))}</div><div class="t big">${sk.total}</div></div>` +
    `<div class="note"><div class="k">${esc(t("flaggedLoc"))}</div><div class="t"><b style="color:var(--red)">${sk.flagged}</b></div></div>` +
    `<div class="keyrow">${sk.RB.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">${esc(t("key17"))}</span></div>` +
    `<div class="keyrow">${sk.RO.map(x => `<span class="sw" style="background:${x};margin:0"></span>`).join("")}<span class="muted">${esc(t("keyFlag"))}</span></div>`;
  return {
    kicker: esc(t("kPaper", ORDER.indexOf(d.paper_id), D.dossiers.length)),
    title: `${esc(short(d))}<span class="soft">${esc(t("tPaper", c.X, c.T))}</span>`,
    lede: esc(t("ledePaper", nv, nv + nf, major)),
    alerts: (d.error ? `<div class="card warn"><b>${esc(t("errPipe"))}</b> ${esc(d.error)}</div>` : "") +
            (d.ingest_warnings || []).map(w => `<div class="card warn"><b>${esc(t("warn"))}</b> ${esc(w)}</div>`).join(""),
    decision: rec.decision || "-", decsub: rec.confidence ? esc(t("conf", tm("LEV", rec.confidence)).replace(/^./, ch => ch.toUpperCase())) : "",
    ro: {q: [run.citations_verified || 0], p: nv + nf ? [nv, nv + nf] : null,
         s: run.seconds ? [Math.round(run.seconds)] : null, c: cost != null ? [Number(cost)] : null},
    ring: {q: (run.citations_verified || 0) + (run.citations_rejected || 0) ? 100 * (run.citations_verified || 0) / ((run.citations_verified || 0) + (run.citations_rejected || 0)) : null,
           p: nv + nf ? 100 * nv / (nv + nf) : null},
    rs: {q: t("rsQ", run.citations_rejected || 0), p: t("rsP", nf, nv + nf), s: run.seconds ? t("rsS1") : t("rsNone"),
         c: cost != null ? t("rsC", Number(cost)) : t("rsNone")},
    lab: [c.V, c.X, c.C],
    stageT: t("stPaper"), stageS: t("ssPaper"),
    spec: sk.spec, notes,
    empty: sk.total ? "" : t("emptyPaper")
  };
}

// a claim's evidence items stay folded behind a one-line count of what they do (supports, contradicts, limits)
function evidenceFold(evs){
  if (!evs || !evs.length) return "";
  const n = {}; for (const x of evs) n[x.effect] = (n[x.effect] || 0) + 1;
  const head = `${esc(t("evid"))} <span class="effs">${Object.entries(n).map(([k, m]) => `<span class="pill eff-${esc(k)}">${m} ${esc(tm("EFF", k))}</span>`).join("")}</span>`;
  return fold(head, evs.map(x => `<div class="ev"><span class="pill eff-${esc(x.effect)}">${esc(tm("EFF", x.effect))}</span> ${esc(x.finding)}${citeList(x.citations)}</div>`).join(""), "quiet evf");
}
// the paper's sections, poured into the fixed slots of the mold
function paperSections(d){
  const r = d.review || {}, st = d.study || {}, rec = r.recommendation || {}, run = d.run || {}, ev = evMap(d);
  const dcc = r.data_code_check || {}, S = {}, sl = t("study");
  S.left = `<section class="cardx"><div class="ph"><div><h2>${esc(t("hSum"))}</h2></div></div>${clampText(d.summary, 9)}` +
    fold(esc(t("studyF")), `<div class="kv"><div>${sl[0]}</div><div>${esc(st.design)}</div><div>${sl[1]}</div><div>${esc(st.population_and_sample_size)}</div>` +
      `<div>${sl[2]}</div><div>${esc((st.data_sources||[]).join("; "))}</div></div>`) + `</section>`;
  S.claims = (d.claims || []).map(cl => { const e = ev[cl.id] || {}, l = label(e) || "Cannot be assessed";
    return acc(`<span class="id">${esc(cl.id)}</span>${badge(e)}${cl.importance ? `<span class="pill">${esc(tm("IMP", cl.importance))}</span>` : ""}`, esc(cl.statement),
      (cl.reported_numbers ? `<div class="rep">${esc(t("reported"))}: ${esc(cl.reported_numbers)}</div>` : "") + citeList(cl.citations) +
      `<div class="asl">${esc(t("assess"))}</div>` + (e.rationale ? `<div class="rat">${esc(e.rationale)}</div>` : `<div class="muted">${esc(t("noAssess"))}</div>`) +
      evidenceFold(e.evidence), "claim-" + cl.id, lcol(l)); }).join("")
    || `<div class="muted">${esc(t("noClaims"))}</div>`;
  let h = `<div class="cols3">`;
  for (const k of ["verified", "failed", "not_run"]){
    const items = dcc[k] || [];
    h += `<div><div class="colh"><span class="lab l-${k}">${esc(t("dcc")[k])}</span><span class="fig sm">${items.length}</span></div>` + (items.length ? "" : `<div class="muted small">${esc(t("noneShort"))}</div>`);
    for (const x of items){
      h += `<div class="card">${esc(x.description)}` +
           (k !== "not_run" ? `<div class="small muted" style="margin-top:6px">${t("repVs", esc(x.reported_value), esc(x.reproduced_value))}</div>`
                            : `<div class="small muted" style="margin-top:4px">${esc(x.reason)}</div>`) + citeList(x.citations) + `</div>`;
    }
    h += `</div>`;
  }
  h += `</div>`;
  const steps = d.reproduction_steps || [], sh = t("stepH");
  if (steps.length){
    let tb = `<div class="scroll"><table class="grid"><tr><th>${sh[0]}</th><th>${sh[1]}</th><th>${sh[2]}</th></tr>`;
    for (const s of steps){
      const i = CITES.push({paper_id: d.paper_id, source: s.file, page: 0, locator: "", quote: ""}) - 1;
      tb += `<tr><td class="num">${s.step}</td><td>${esc(s.purpose)} ${s.ok ? "" : `<span class="badge sev-minor">${esc(t("error"))}</span>`}</td><td><button class="cite" data-i="${i}"><span>${esc(String(s.file).split("/").pop())}</span></button></td></tr>`;
    }
    h += fold(`${esc(t("scripts"))} <span class="pill">${steps.length}</span>`, tb + `</table></div>`);
  }
  S.data = h;
  const order = {critical: 0, major: 1, minor: 2};
  const probs = [...(r.documented_problems || [])].sort((a, b) => (order[a.severity] ?? 3) - (order[b.severity] ?? 3));
  h = probs.length ? "" : `<div class="muted">${esc(t("noneDoc"))}</div>`;
  const PC = {critical: "var(--red)", major: "#ff9a73"};
  for (const p of probs) h += acc(`${sev(p.severity)}<span>${esc(tm("CAT", p.category))}</span>` +
    `${p.claim_ids && p.claim_ids.length ? `<span class="pill">${esc(t("affects", p.claim_ids.join(", ")))}</span>` : ""}`, esc(p.problem), citeList(p.citations), "", PC[p.severity] || "var(--grey)");
  const auto = d.automated_checks || [], miss = r.missing_information || [];
  if (auto.length) h += fold(`${esc(t("autoChecks"))} <span class="pill">${auto.length}</span>`,
    auto.map(a => `<div class="card"><span class="pill">${esc(tm("CHK", a.check))}</span> ${esc(a.detail)}${citeList([a.citation])}</div>`).join(""));
  if (miss.length) h += fold(`${esc(t("missing"))} <span class="pill">${miss.length}</span>`,
    miss.map(m => `<div class="card">${esc(m.item)}<div class="small muted" style="margin-top:4px">${esc(t("why"))} ${esc(m.why_it_matters)}</div>${citeList(m.citations, false, true)}</div>`).join(""));
  S.probs = h;
  const qs = r.questions_for_authors || [];
  S.bottom = `<section class="cardx"><div class="ph"><div><h2>${esc(t("hQ"))}</h2><div class="sub">${esc(t("qS"))}</div></div><span class="tag">${qs.length}</span></div>` +
    (qs.length ? `<div class="qgrid">` + qs.map((q, i) => `<div class="qt"><span class="qn">${String(i + 1).padStart(2, "0")}</span>${esc(q.question)}${citeList(q.citations, false, true)}</div>`).join("") + `</div>`
               : `<div class="muted" style="margin-top:12px">${esc(t("noneQ"))}</div>`) + `</section>`;
  S.right = `<section class="cardx"><div class="ph"><div><h2>${esc(t("hRec"))}</h2>` +
    (rec.confidence ? `<div class="sub">${esc(t("conf", tm("LEV", rec.confidence)).replace(/^./, ch => ch.toUpperCase()))}</div>` : "") +
    `</div><span class="tag ${hot(rec.decision) ? "r" : "b"}">${esc(decT(rec.decision || "-"))}</span></div>${clampText(rec.rationale || "", 8)}</section>`;
  const notes = d.postprocessing_notes || [];
  S.foot = `<div class="footer">${esc(t("foot", run.citations_verified || 0, run.citations_rejected || 0))}<br>` +
    `${esc(t("runLine", run.seconds, Number((run.usage || {}).cost_usd || 0).toFixed(3), models(run.models_used)))}` +
    (notes.length ? fold(esc(t("ppNotes")), `<ul>${notes.map(n => `<li>${esc(n)}</li>`).join("")}</ul>`, "quiet") : "") + `</div>`;
  const cnt = {claims: (d.claims || []).length, data: nvf(dcc), gaps: probs.length, q: qs.length};
  return {S, cnt};
}
const nvf = dcc => ["verified", "failed", "not_run"].reduce((a, k) => a + (dcc[k] || []).length, 0);

// the collection's own view: the papers and the problem heatmap on the left, the contradicted claims on the right,
// where the quotes come from and the editor's findings below
function collLeft(){
  const S = (D.collection || {}).summary || {}, n = D.dossiers.length, TB = t("colTabs");
  let cit = 0; for (const d of D.dossiers) cit += (d.run || {}).citations_verified || 0;
  let h = `<section class="cardx tabs"><div class="who"><span class="av">${ICON.doc}</span><b>${esc(D.collection_name || "")}</b><small>${esc(t("collSub", n, cit))}</small></div>` +
    `<div class="tabbar"><button class="tab on" data-tab="p">${esc(TB[0])} <span class="n">${n}</span></button><button class="tab" data-tab="o">${esc(TB[1])}</button></div>` +
    `<div class="tp on" data-tp="p"><div class="plist">` + D.dossiers.map(d => {
      const r = (d.review || {}).recommendation || {}, c = counts(d), hr = hot(r.decision);
      return `<button class="prow2" data-go="${esc(d.paper_id)}"><span><b>${esc(short(d))}</b><small>${esc(t("pcRow", c.X, c.T, (d.run || {}).citations_verified || 0))}</small></span>` +
        `<span class="dpill ${hr ? "r" : ""}">${esc(decT(r.decision || "-"))}</span></button>`; }).join("") + `</div></div>` +
    `<div class="tp" data-tp="o">${S.overview ? `<p class="sumt sm" style="margin:0">${esc(S.overview)}</p>` : `<div class="muted">${esc(t("noOverview"))}</div>`}</div></section>`;
  // problems by category: one row per category, one column per paper, coloured by the most severe
  const SEVO = {critical: 0, major: 1, minor: 2}, cats = new Map();
  D.dossiers.forEach((d, j) => { for (const p of ((d.review || {}).documented_problems || [])){
    const k = p.category || "-"; if (!cats.has(k)) cats.set(k, D.dossiers.map(() => ({n: 0, s: 3})));
    const c = cats.get(k)[j]; c.n++; c.s = Math.min(c.s, SEVO[p.severity] ?? 2); } });
  const maxN = Math.max(1, ...[...cats.values()].flat().map(c => c.n));
  let heat = "";
  if (cats.size){
    heat = `<div class="heat" style="grid-template-columns:minmax(104px,1.5fr) repeat(${n},minmax(0,1fr))"><span></span>` +
      D.dossiers.map(d => `<span class="hc" data-go="${esc(d.paper_id)}" title="${esc(d.paper_id)}">${esc(short(d).split(" ")[0])}</span>`).join("");
    const top = Math.max(...[...cats.values()].flat().map(c => c.n));
    for (const [k, row] of cats){
      heat += `<span class="hr">${esc(tm("CAT", k))}</span>` + row.map((c, j) => c.n
        ? `<span class="hm v${Math.min(2, c.s)}${c.n === top ? " mx" : ""}" style="--a:${(.45 + .55 * c.n / maxN).toFixed(2)}" data-go="${esc(D.dossiers[j].paper_id)}" data-tip="${esc(short(D.dossiers[j]) + " · " + tm("CAT", k))}" data-tipb="${esc(t("probsN", c.n) + " · " + tm("SEV", ["critical", "major", "minor"][Math.min(2, c.s)]))}">${c.n}</span>`
        : `<span class="hm e"></span>`).join("");
    }
    heat += `</div><div class="keyrow" style="margin-top:14px"><span><i class="sw" style="background:var(--red)"></i>${esc(tm("SEV", "critical"))}</span>` +
            `<span><i class="sw" style="background:#ff8050"></i>${esc(tm("SEV", "major"))}</span><span><i class="sw" style="background:#968c7d"></i>${esc(tm("SEV", "minor"))}</span></div>`;
  }
  h += `<section class="cardx"><div class="ph"><div><h2>${esc(t("heatT"))}</h2><div class="sub">${esc(t("heatS"))}</div></div></div>${heat || `<div class="muted" style="margin-top:14px">${esc(t("heatNone"))}</div>`}</section>`;
  return h;
}
const collRight = () => contraBoard(D.dossiers);
function contraBoard(ds){
  let h = "";
  // the contradicted claims, ranked by the quotes behind them
  const contra = [];
  for (const d of ds){ const ev = evMap(d);
    for (const cl of d.claims || []) if (label(ev[cl.id]) === "Contradicted") contra.push({d, cl, q: claimQuotes(d, cl.id).length}); }
  contra.sort((a, b) => b.q - a.q);
  h += `<section class="cardx"><div class="ph"><div><h2>${esc(t("contra"))}</h2><div class="sub">${esc(t("boardS"))}</div></div>` +
       `<span class="tag ${contra.length ? "r" : ""}">${contra.length}</span></div><div class="board">` +
       (contra.length ? contra.slice(0, 8).map((x, i) => `<button class="brow" data-claim="${esc(x.cl.id)}" data-pid="${esc(x.d.paper_id)}"><span class="rk">#${i + 1}</span>` +
         `<span><b>${esc(short(x.d))} · ${esc(x.cl.id)}</b><small>${esc(x.cl.statement || "")}</small></span><span class="q">${esc(t("nQ", x.q))}</span></button>`).join("")
         : `<div class="muted">${esc(t("none"))}</div>`) + `</div></section>`;
  return h;
}
function collCenter(){
  const S = (D.collection || {}).summary || {}, B = t("boxes");
  let h = "";
  // the editor's findings across papers, one tab each
  const pidPills = list => (list || []).map(p => `<span class="pill go" data-go="${esc(p)}" title="${esc(p)}">${esc(shortId(p))}</span>`).join(" ");
  const ids = x => (x.citations || []).length ? "" : pidPills(x.paper_ids);
  const ov = (D.collection||{}).overlaps || {}, oc = S.overlap_citations || {};
  const TT = t("tabsT"), tabs = [
    ["c", B[0], S.conflicting_findings || [], x => `${esc(x.description)} ${ids(x)}${citeList(x.citations, true, true)}`],
    ["s", B[1], S.shared_data || [], x => `<b>${esc(x.resource)}</b>: ${esc(x.evidence)} ${ids(x)}${citeList(x.citations, true, true)}`],
    ["w", B[2], S.common_weaknesses || [], x => `${esc(x.issue)} ${ids(x)}${citeList(x.citations, true, true)}`],
    ["f", B[3], S.further_evidence_needed || [], x => `${esc(x.need)} ${ids(x)}${citeList(x.citations, true, true)}`],
    ["o", t("overlap"), Object.entries(ov), ([k, v]) => `<b>${esc(k)}</b> ${pidPills(v)}${citeList(oc[k], true, true)}`],
  ];
  const on = Math.max(0, tabs.findIndex(x => x[2].length));
  h += `<section class="cardx tabs"><div class="ph" style="margin-bottom:10px"><div><h2>${esc(t("findT"))}</h2><div class="sub">${esc(t("findS"))}</div></div></div><div class="tabbar pills">` +
    tabs.map(([k, title, items], i) => `<button class="tab${i === on ? " on" : ""}" data-tab="${k}" title="${esc(title)}">${esc(TT[i])} <span class="n">${items.length}</span></button>`).join("") + `</div>` +
    tabs.map(([k, , items, f], i) => `<div class="tp${i === on ? " on" : ""}" data-tp="${k}">` +
      (items.length ? items.map(x => `<div class="row">${f(x)}</div>`).join("") : `<div class="muted">${esc(k === "o" ? t("noOverlap") : t("noneId"))}</div>`) + `</div>`).join("") + `</section>`;
  return h;
}
// how the review ran: the figures of the run, then one bar per paper (they run side by side) and the collection summary
function journey(){
  const n = D.dossiers.length; if (!n) return "";
  let T = 0, cit = 0;
  const rows = D.dossiers.map(d => { const r = d.run || {}; T += counts(d).T; cit += r.citations_verified || 0;
    return {d, s: +r.seconds || 0, c: (r.usage || {}).cost_usd}; });
  const pmax = Math.max(0, ...rows.map(r => r.s)), fresh = RUN.seconds && !(RUN.reused_dossiers || []).length;
  const total = Math.max(pmax, fresh ? +RUN.seconds : 0), cost = RUN.cost_usd;
  const stats = [[t("jP"), n], [t("jC"), T], [t("jQ"), cit], [t("RO").s, total ? dur([total]) : "—"], [t("RO").c, cost != null ? "$" + Number(cost).toFixed(2) : "—"]];
  const pct = x => 100 * x / (total || 1), tk = total > 300 ? 60 : 30;
  const bar = (lab, go, x0, x, c, val, i) => `<div class="gr"><span class="gn"${go ? ` data-go="${esc(go)}"` : ""} title="${esc(go || lab)}">${esc(lab)}</span>` +
    `<span class="gt" style="--tk:${pct(tk).toFixed(3)}%"><i class="gb" style="left:${pct(x0).toFixed(2)}%;width:${Math.max(.8, pct(x)).toFixed(2)}%;--c:${c};--i:${i}"></i></span><span class="gv">${val}</span></div>`;
  let g = rows.map((r, i) => bar(short(r.d), r.d.paper_id, 0, r.s, "linear-gradient(90deg,#8fa9f6,var(--blue))",
    esc(dur([r.s]) + (r.c != null ? " · $" + Number(r.c).toFixed(2) : "")), i)).join("");
  if (fresh && RUN.seconds > pmax + 1) g += bar(t("jSum"), "", pmax, RUN.seconds - pmax, "#8c93a3", esc(dur([RUN.seconds - pmax])), rows.length);
  const act = typeof window.JOURNEY_ACT === "function" ? window.JOURNEY_ACT() : "";
  const model = RUN.model ? String(RUN.model).replace(/^\w+:/, "") : "";
  return `<section class="cardx jy"><div class="ph"><div><h2>${esc(t("jT"))}</h2><div class="sub">${esc(t("jS", n))}</div></div>` +
    `<div class="jtools">${model ? `<span class="tag">${esc(model)}</span>` : ""}${act}</div></div>` +
    `<div class="stats">${stats.map(([k, v]) => `<div class="st">${esc(k)}<b>${esc(v)}</b></div>`).join("")}</div>` +
    (total ? `<div class="gantt">${g}<div class="gaxis"><span></span><span class="ax"><span>0s</span><span>${esc(dur([total]))}</span></span><span></span></div></div>`
           : `<div class="muted" style="margin-top:14px">${esc(t("jNone"))}</div>`) + `</section>`;
}
function collectionBody(){
  const S = (D.collection || {}).summary || {}, B = t("boxes"), KL = t("KIND"), n = D.dossiers.length;
  let h = "";
  // where the quotes come from
  const kindN = Object.fromEntries(KINDS.map(k => [k[0], 0]));
  let bands = "", tot = 0;
  for (const d of D.dossiers){
    const cs = paperCites(d); for (const c of cs){ kindN[c._k]++; tot++; }
    bands += `<div class="band"><div class="bl" data-go="${esc(d.paper_id)}">${esc(short(d))}<small>${esc(t("distinctQ", cs.length))}</small></div><div>${honeycomb(cs)}</div></div>`;
  }
  h += `<div class="lower">${collCenter()}<section class="sec"><div class="ph"><div><h2>${esc(t("cb03"))}</h2><div class="sub">${esc(t("cb03s"))}</div></div><span class="tag">${esc(t("kindsS", tot))}</span></div>` +
       `<div class="kstats">${KINDS.filter(k => kindN[k[0]]).map(k => `<span class="ks" style="--c:${k[1]}"><b>${Math.round(100 * kindN[k[0]] / Math.max(1, tot))}%</b>${esc(KL[k[0]])}</span>`).join("")}</div>` +
       `<div class="bands">${bands}</div></section></div>`;
  h += `<div class="footer">${esc(t("runColl", RUN.seconds, Number(RUN.cost_usd||0).toFixed(3), RUN.papers || n, models(RUN.models_used) || RUN.model || ""))}</div>`;
  return h;
}

// ---- applying a data set to the mold
let CHART = null;
function applyModel(M){
  swapText($("#kicker"), M.kicker);
  swapText($("#title"), M.title, 40);
  swapText($("#lede"), M.lede, 80);
  $("#main").className = "tone-" + (M.tone || (M.decision === "-" ? "g" : hot(M.decision) ? "r" : "b"));
  const dt = decT(M.decision);
  swapText($("#dec"), esc(dt === "-" ? "—" : dt), 20);
  swapText($("#decsub"), M.decsub, 60);
  const def = tm("DEF", M.decision);
  swapText($("#decdef"), M.decdef != null ? M.decdef : def !== String(M.decision) ? esc(def) : "", 90);
  for (const [k, fmt] of READOUTS){ const el = $("#ro-" + k); roll(el, M.ro[k], fmt);
    el.classList.toggle("g", M.ro[k] == null); swapText($("#rs-" + k), (M.rs || {})[k] || "", 60);
    const rg = $("#rg-" + k), pv = (M.ring || {})[k];
    if (rg){ rg.style.setProperty("--p", pv == null ? 0 : pv.toFixed(1)); rg.classList.toggle("off", pv == null); } }
  const [V, X, C] = M.lab;
  $(".lbar .sv").style.flexGrow = V; $(".lbar .sx").style.flexGrow = X; $(".lbar .sc").style.flexGrow = C;
  tnum($("#nV"), V); tnum($("#nX"), X); tnum($("#nC"), C);
  swapText($("#stageT"), esc(M.stageT)); swapText($("#stageS"), esc(M.stageS), 50);
  CHART.set(M.spec);
  const msg = $("#chartmsg"); msg.textContent = M.empty; msg.classList.toggle("on", !!M.empty);
  return [[$("#alerts"), M.alerts], [$("#notes"), M.notes, 70]];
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
  const a = b._anim = b.animate([{height: h0 + "px"}, {height: h1 + "px"}], {duration: 640, easing: EASE_CSS});
  a.onfinish = a.oncancel = () => { b.style.overflow = ""; };
  (sum ? S : P).animate([{opacity: 0, transform: "translateY(14px)"}, {opacity: 1, transform: "none"}], {duration: 500, easing: EASE_CSS});
}
function scroller(){ const m = $("#main"); return m.scrollHeight > m.clientHeight + 1 && getComputedStyle(m).overflowY !== "visible" ? m : document.scrollingElement; }

let CURRENT = null;
function show(v){
  const prev = CURRENT, d = D.dossiers.find(x => x.paper_id === v);
  if (v === prev){ scroller().scrollTo({top: 0, behavior: REDUCED ? "auto" : "smooth"}); return; }
  CURRENT = v; closeEvidence();
  const first = flipFirst([$("#ropanel"), $("#stage"), $("#body")]);
  const fills = applyModel(d ? paperModel(d) : LIVE ? LIVE.model() : summaryModel());
  if (d){
    const {S, cnt} = paperSections(d); let i = 0;
    fills.push([$("#sideL"), S.left + S.right, 0], [$("#sideR"), contraBoard([d]), 50], [$("#sideB"), S.bottom, 70]);
    for (const k of ["probs", "claims", "data", "foot"]) fills.push([document.querySelector(`[data-slot="${k}"]`), S[k], 35 * i++]);
    tnum($("#cntGaps"), cnt.gaps); tnum($("#cntClaims"), cnt.claims); tnum($("#cntData"), cnt.data);
  } else fills.push([$("#sideL"), LIVE && LIVE.left ? LIVE.left() : collLeft(), 0], [$("#sideR"), LIVE && LIVE.right ? LIVE.right() : collRight(), 50],
                    [$("#sideB"), LIVE && LIVE.center ? LIVE.center() : journey(), 70]);
  $(".dash3").classList.toggle("pv", !!d);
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
  let h = `<button data-v="summary" data-tip="${esc(t("coll"))}" data-tipb="${esc(t("navColl", D.dossiers.length))}">${esc(t("coll"))}</button>`;
  for (const d of D.dossiers){
    const dec = ((d.review||{}).recommendation || {}).decision;
    h += `<button data-v="${esc(d.paper_id)}" data-tip="${esc(d.paper_id)}" data-tipb="${esc(decT(dec || "-"))}"><i class="dot ${hot(dec) ? "r" : "b"}"></i>${esc(short(d))}</button>`;
  }
  $("#navlist").innerHTML = h;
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
  $("#prev").disabled = i <= 0; $("#next").disabled = i >= n - 1;
  $("#pos").textContent = i ? t("pos", i, n - 1) : t("coll");
  const nx = ORDER[i + 1], nd = D.dossiers.find(x => x.paper_id === nx);
  $("#nextname").textContent = nd ? t("next", short(nd)) : t("last");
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
    body += `<div class="muted" style="padding:30px 4px">${esc(t("noPreview", e && e.error))}</div>`;
  } else if (e.kind === "pdf"){
    const p = D.pages[e.page];
    body += `<div class="pagewrap"><img src="${esc(p.img)}" alt="${esc(t("pageW", c.page))}">` +
      e.rects.map(r => `<div class="hl" style="left:${r[0]*100}%;top:${r[1]*100}%;width:${r[2]*100}%;height:${r[3]*100}%"></div>`).join("") + `</div>`;
    if (!e.rects.length) body += `<div class="muted small" style="margin-top:8px">${esc(t("noRects"))}</div>`;
  } else if (e.kind === "text"){
    const txt = D.files[e.file] || "", off = e.offset || 0, hits = new Set(e.lines || []);
    body += `<pre class="code">` + txt.split("\n").map((l, i) => `<span class="ln${hits.has(i+1)?" hit":""}"><span class="n">${i+1+off}</span>${esc(l)}</span>`).join("") + `</pre>`;
  } else if (e.kind === "table"){
    if (!e.rows || !e.rows.length) body += `<div class="muted">${esc(e.note || "")}</div>`;
    else {
      body += `<div class="muted small" style="margin-bottom:8px">${esc(t("sheetInfo", e.sheet, e.nrows))}</div><div class="scroll"><table class="sheet"><tr><th></th>${e.header.map(x=>`<th>${esc(x)}</th>`).join("")}</tr>` +
        e.rows.map(row => `<tr class="${row[0]===e.row?"hit":""}"><th>${row[0]}</th>${row.slice(1).map((v,j)=>`<td class="${row[0]===e.row&&j===e.col?"hitcell":""}" title="${esc(v)}">${esc(v)}</td>`).join("")}</tr>`).join("") + `</table></div>`;
    }
  }
  $("#aside").innerHTML = `<div class="head"><div><div class="t">${esc(shortId(c.paper_id))}</div><div class="s">${esc(locText(c))}${c.section && c.section !== "Front matter" ? " · § " + esc(c.section) : ""}</div></div><button class="x" id="closeev" aria-label="${esc(t("closeEv"))}">×</button></div><div class="body">${body}</div>`;
  $("#aside").scrollTop = 0;
  if (!REDUCED) $("#aside .body").animate([{opacity: 0, transform: "translateX(20px)"}, {opacity: 1, transform: "none"}], {duration: 420, delay: opening ? 120 : 0, easing: EASE_CSS, fill: "backwards"});
  const first = document.querySelector("#aside .hl, #aside .ln.hit, #aside tr.hit");
  const go = () => first && first.scrollIntoView({block:"center"});
  const img = document.querySelector("#aside img");
  if (img && !img.complete) img.onload = go; else setTimeout(go, opening ? 440 : 60);  // after the column has opened
}

// ---- language switch: every label is redrawn in place; the page, the chart and the scroll position stay
function staticText(){
  document.documentElement.lang = LANG;
  document.title = t("doc", D.collection_name);
  document.querySelectorAll("[data-t]").forEach(el => { el.textContent = t(el.dataset.t); });
  $("#wordmark").textContent = t("brand");
  for (const [k] of READOUTS) $("#rol-" + k).textContent = t("RO")[k];
  document.querySelectorAll(".lang button").forEach(b => b.classList.toggle("on", b.dataset.lang === LANG));
  $("#prev").setAttribute("aria-label", t("prev")); $("#next").setAttribute("aria-label", t("nextA"));
}
function setLang(l){
  if (l === LANG || !I18N[l]) return;
  LANG = l;
  try { localStorage.setItem("lang", l); } catch (e) {}
  try { const u = new URL(location.href); if (u.searchParams.has("lang")){ u.searchParams.set("lang", l); history.replaceState(null, "", u); } } catch (e) {}
  staticText(); renderNav(); fillSum();
  LANG_HOOKS.forEach(f => f());
  const v = CURRENT; CURRENT = null; show(v);
}
// the collection view's sections, or the live run's element while a review runs
function fillSum(){
  const S = $("#bodySum");
  if (LIVE){ if (S.firstChild !== LIVE.el || S.childNodes.length > 1){ S.textContent = ""; S.append(LIVE.el); } }
  else S.innerHTML = collectionBody();
}
// another data set (another run, or more dossiers of the running one) poured into the same mold
function loadData(nd, more){
  D = fillLabels(nd); ORDER = ["summary", ...D.dossiers.map(d => d.paper_id)];
  RUN = (D.run || {}).run || (D.collection || {}).run || {};
  for (const k in MAINPDF) delete MAINPDF[k];
  document.title = t("doc", D.collection_name || "");
  renderNav(); fillSum();
  const v = ORDER.includes(CURRENT) ? CURRENT : "summary";
  if (more && v === CURRENT && v !== "summary"){ moveNav(v); return; }  // the dossier on screen has not changed
  CURRENT = null; show(v);
}

// one delegated handler for every clickable thing
document.addEventListener("click", ev => {
  const sm = (ev.target.closest ? ev.target : document.body).closest("details.fold > summary");
  if (sm){ ev.preventDefault(); return toggleFold(sm.parentElement); }
  const mo = (ev.target.closest ? ev.target : document.body).closest("[data-more]");
  if (mo){ const c = mo.previousElementSibling; if (c){ const open = c.classList.toggle("open"); mo.textContent = t(open ? "less" : "more"); } return; }
  const el = (ev.target.closest ? ev.target : document.body).closest("[data-i],[data-claim],[data-go],[data-v],[data-step],[data-lang],[data-tab],#closeev");
  if (!el) return;
  if (el.dataset.tab){ const box = el.closest(".tabs");
    box.querySelectorAll(".tab").forEach(b => b.classList.toggle("on", b === el));
    box.querySelectorAll(".tp").forEach(x => x.classList.toggle("on", x.dataset.tp === el.dataset.tab)); return; }
  if (el.id === "closeev") return closeEvidence();
  if (el.dataset.lang) return setLang(el.dataset.lang);
  if (el.dataset.step) return step(+el.dataset.step);
  if (el.dataset.v) return show(el.dataset.v);
  if (el.dataset.go){ ev.preventDefault(); return show(el.dataset.go); }
  if (el.dataset.i !== undefined) return showEvidence(CITES[+el.dataset.i], el);
  if (el.dataset.claim){
    const same = el.dataset.pid === CURRENT, id = "claim-" + el.dataset.claim;
    if (!same) show(el.dataset.pid);
    setTimeout(() => { const el = document.getElementById(id); if (!el) return;
      if (el.tagName === "DETAILS" && !el.open) toggleFold(el);
      el.scrollIntoView({behavior: REDUCED ? "auto" : "smooth", block: "start"});
      el.animate([{boxShadow: "0 0 0 3px rgba(240,71,26,.55)"}, {boxShadow: "0 0 0 3px rgba(240,71,26,0)"}], {duration: 1600, delay: 300}); }, same ? 0 : 700);
  }
});
document.addEventListener("keydown", ev => {
  if (ev.key === "Escape") return closeEvidence();
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || (ev.target.closest ? ev.target : document.body).closest("input,textarea,select,[contenteditable],summary")) return;
  if (ev.key === "ArrowRight" || ev.key === "ArrowLeft"){ ev.preventDefault(); step(ev.key === "ArrowRight" ? 1 : -1); }
});

// tooltip
const tip = $("#tip");
document.addEventListener("mouseover", ev => {
  const el = (ev.target.closest ? ev.target : document.body).closest("[data-tipc],[data-tip]");
  if (!el){ tip.classList.remove("on"); return; }
  if (el.dataset.tipc !== undefined){
    const c = CITES[+el.dataset.tipc], q = c.quote || "";
    tip.innerHTML = `<div class="tt"><span class="sw" style="background:${KCOL[c._k] || "#2a55e5"}"></span>${esc(locText(c))}</div>${q ? "“" + esc(q.length > 200 ? q.slice(0, 197) + "…" : q) + "”" : ""}`;
  } else tip.innerHTML = `<div class="tt">${esc(el.dataset.tip)}</div>${esc(el.dataset.tipb || "")}`;
  tip.classList.add("on");
});
const hideTip = () => tip.classList.remove("on");
addEventListener("scroll", hideTip, {capture: true, passive: true});
addEventListener("hashchange", hideTip);
document.addEventListener("mousemove", ev => {
  if (!tip.classList.contains("on")) return;
  if (!(ev.target.closest ? ev.target : document.body).closest("[data-tipc],[data-tip]")) return hideTip();
  const x = Math.min(ev.clientX + 14, innerWidth - tip.offsetWidth - 8), y = ev.clientY + 16 + tip.offsetHeight > innerHeight ? ev.clientY - tip.offsetHeight - 10 : ev.clientY + 16;
  tip.style.left = x + "px"; tip.style.top = y + "px";
});

(function init(){
  $("#ros").innerHTML = READOUTS.map(([k]) => `<div class="ro"><span class="lab" id="rol-${k}"></span><span class="fig" id="ro-${k}"></span><div class="rs" id="rs-${k}"></div>` +
    (k === "q" || k === "p" ? `<span class="ring" id="rg-${k}"></span>` : `<span class="mi">${ICON[k]}</span>`) + `</div>`).join("");
  staticText();
  renderNav();
  fillSum();
  CHART = new Iso($("#chart"));
  let pend = 0;  // the tab marker follows its tab when the page is resized
  new ResizeObserver(() => { cancelAnimationFrame(pend); pend = requestAnimationFrame(() => { if (CURRENT) moveNav(CURRENT); }); }).observe($("#main"));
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
