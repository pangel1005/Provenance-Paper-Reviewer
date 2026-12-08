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
:root{
  --bg:#0d0e10; --panel:#15161a; --panel2:#1b1c21; --line:#2a2c32; --line2:#363941; --ink:#ececef; --ink2:#c9cbd1;
  --muted:#8b9099; --dim:#5d626c; --grid:rgba(255,255,255,.028);
  --accent:#ff6a1a; --accent-bg:rgba(255,106,26,.13); --accent-line:rgba(255,106,26,.45);
  --b1:#dce8ff; --b2:#9dbdff; --b3:#5b8ff9; --b4:#3266e3; --b5:#1f3f99; --hexoff:#1f2126;
  --ok:#3ddc84; --na:#3c3f47; --na-ink:#a6abb4;
  --mono:ui-monospace,"JetBrains Mono","SFMono-Regular","Cascadia Mono",Consolas,monospace;
  --sans:Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --r:14px;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font:14px/1.55 var(--sans);color:var(--ink);background:var(--bg);-webkit-font-smoothing:antialiased}
::selection{background:var(--accent);color:#000}
*{scrollbar-width:thin;scrollbar-color:var(--line2) transparent}
a{color:var(--b2)}
code{font:12.5px var(--mono);color:var(--b1);background:var(--panel2);border:1px solid var(--line);border-radius:5px;padding:0 5px}

/* ---------- top bar ---------- */
header{height:58px;display:flex;align-items:center;gap:18px;padding:0 18px;border-bottom:1px solid var(--line);background:var(--bg)}
.brand{display:flex;align-items:center;gap:12px;color:var(--ink);min-width:0}
.mark{display:grid;grid-template-columns:repeat(3,6px);gap:2px}
.mark i{width:6px;height:6px;border-radius:1.5px;background:var(--ink)}
.mark i.o{background:var(--accent)} .mark i.e{background:transparent}
.brand .coll{font:12px var(--mono);color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border-left:1px solid var(--line);padding-left:12px}
header .stats{margin-left:auto;display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.chip{font:12px var(--mono);color:var(--muted);border:1px solid var(--line);background:var(--panel);border-radius:8px;padding:4px 10px;white-space:nowrap}
.chip b{color:var(--ink);font-weight:600}
.chip .dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);margin-right:6px;box-shadow:0 0 8px var(--ok)}

/* ---------- layout ---------- */
.app{display:grid;grid-template-columns:250px minmax(0,1fr) minmax(340px,38%);height:calc(100% - 58px)}
nav{overflow:auto;padding:14px 12px;border-right:1px solid var(--line);background:var(--panel)}
nav .sep{font:11px var(--mono);text-transform:uppercase;letter-spacing:.12em;color:var(--dim);padding:16px 10px 6px;display:flex;align-items:center;gap:8px}
nav .sep::after{content:"";flex:1;height:1px;background:var(--line)}
nav button{display:block;width:100%;text-align:left;border:1px solid transparent;background:none;padding:9px 10px;border-radius:10px;cursor:pointer;color:var(--ink2);font:inherit;margin:2px 0}
nav button:hover{background:var(--panel2)}
nav button.active{background:var(--panel2);border-color:var(--line2);color:var(--ink)}
nav .pid{font-weight:600;font-size:13px;word-break:break-word;display:flex;gap:8px;align-items:baseline}
nav .pid .n{font:11px var(--mono);color:var(--dim);white-space:nowrap}
nav .sub{font:11.5px var(--mono);color:var(--muted);margin-top:5px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
main{overflow:auto;container-type:inline-size;padding:26px 30px 70px;background-color:var(--bg);
  background-image:linear-gradient(var(--grid) 1px,transparent 1px),linear-gradient(90deg,var(--grid) 1px,transparent 1px);
  background-size:48px 48px}
aside{border-left:1px solid var(--line);background:var(--panel);overflow:auto;display:flex;flex-direction:column}

/* ---------- type ---------- */
.eyebrow{font:11.5px var(--mono);text-transform:uppercase;letter-spacing:.14em;color:var(--muted);display:flex;align-items:center;gap:8px}
.eyebrow::before{content:"";width:7px;height:7px;background:var(--accent);border-radius:1px}
main h2{font-size:34px;line-height:1.12;font-weight:500;letter-spacing:-.02em;margin:10px 0 4px;word-break:break-word}
main h2 .soft{color:var(--dim);display:block}
main h3{font:12px var(--mono);text-transform:uppercase;letter-spacing:.13em;color:var(--muted);margin:38px 0 12px;padding-top:14px;
  border-top:1px solid var(--line);display:flex;align-items:center;gap:10px}
main h3 .no{color:var(--accent)}
main h4{font-size:13.5px;font-weight:600;margin:18px 0 8px;color:var(--ink2);display:flex;align-items:center;gap:8px}
.meta{color:var(--muted);font-size:12.5px}
p{color:var(--ink2)}

/* ---------- surfaces ---------- */
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px;margin:10px 0}
.card:hover{border-color:var(--line2)}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:18px 20px;margin:16px 0;position:relative}
.panel .ph{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:14px}
.panel .ph .t{font-size:17px;font-weight:550}
.ticks{position:relative}
.ticks::before,.ticks::after{content:"";position:absolute;width:6px;height:6px;background:var(--accent);opacity:.9}
.ticks::before{top:-1px;left:-1px}.ticks::after{bottom:-1px;right:-1px}

/* ---------- dot-matrix tiles ---------- */
.dots .off{opacity:.07}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:0;background:var(--panel);border:1px solid var(--line);border-radius:var(--r);overflow:hidden;margin:18px 0}
.tile{background:var(--panel);box-shadow:1px 0 0 var(--line),0 1px 0 var(--line);padding:16px 16px 13px;min-height:96px;display:flex;flex-direction:column;justify-content:space-between;gap:12px}
.tile .tv{color:var(--ink);line-height:0}
.tile .tv.hot{color:var(--accent)} .tile .tv.cool{color:var(--b2)}
.tile .tl{font:11px var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted)}

/* ---------- honeycomb citation map ---------- */
.map{display:grid;grid-template-columns:minmax(0,1fr) 210px;gap:16px}
.bands{overflow:auto;padding-bottom:4px}
.band{display:grid;grid-template-columns:140px minmax(0,1fr);align-items:center;gap:14px;padding:8px 0;border-bottom:1px dashed var(--line)}
.band:last-child{border-bottom:0}
.band .bl{font:12px var(--mono);color:var(--ink2);word-break:break-word;cursor:pointer}
.band .bl small{display:block;color:var(--dim);font-size:11px;margin-top:2px}
.band .bl:hover{color:var(--ink)}
svg.hex polygon{stroke:var(--bg);stroke-width:1.2}
svg.hex polygon.c{cursor:pointer;transition:filter .12s}
svg.hex polygon.c:hover,svg.hex polygon.active{stroke:#fff;stroke-width:1.6;filter:brightness(1.25)}
.legend{background:var(--panel2);border:1px solid var(--line);border-radius:12px;padding:12px 12px 8px;align-self:start;font-size:12.5px}
.legend .lt{font:11px var(--mono);text-transform:uppercase;letter-spacing:.1em;color:var(--muted);margin-bottom:8px}
.legend .li{display:flex;align-items:center;gap:9px;padding:4px 0;color:var(--ink2)}
.legend .li span:last-child{margin-left:auto;font:12px var(--mono);color:var(--muted)}
.sw{width:11px;height:11px;border-radius:2.5px;flex:none}
.hexi{display:inline-block;width:13px;height:15px;clip-path:polygon(50% 0,100% 25%,100% 75%,50% 100%,0 75%,0 25%);flex:none}
.hexrow{display:inline-flex;gap:2px;flex-wrap:wrap;vertical-align:middle}
.hexrow .hexi{cursor:pointer}
.hexrow.big .hexi{width:22px;height:25px}
.hexrow .hexi:hover{filter:brightness(1.3)}

/* ---------- labels & badges ---------- */
.badge{display:inline-flex;align-items:center;gap:6px;font:600 11.5px var(--mono);padding:2px 9px;border-radius:7px;white-space:nowrap;border:1px solid transparent}
.badge::before{content:"";width:7px;height:7px;border-radius:1.5px;background:currentColor}
.v-Verified{color:var(--b2);background:rgba(91,143,249,.12);border-color:rgba(91,143,249,.35)}
.v-Contradicted{color:var(--accent);background:var(--accent-bg);border-color:var(--accent-line)}
.v-Cannot{color:var(--na-ink);background:rgba(255,255,255,.04);border-color:var(--line2)}
.sev-critical{color:#111;background:var(--accent);border-color:var(--accent)}
.sev-critical::before{background:#111}
.sev-major{color:var(--accent);background:var(--accent-bg);border-color:var(--accent-line)}
.sev-minor{color:var(--na-ink);background:rgba(255,255,255,.04);border-color:var(--line2)}
.pill{font:11px var(--mono);color:var(--muted);border:1px solid var(--line2);border-radius:6px;padding:0 7px;white-space:nowrap}
.rec{font-size:15px;font-weight:600}
.reccard{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.reccard .rv svg{max-width:100%;height:auto}
.reccard .rv{line-height:0;color:var(--b2)} .reccard .rv.hot{color:var(--accent)}
.reccard .rt{color:var(--ink2);font-size:13.5px}

/* ---------- citations ---------- */
.cites{margin:8px 0 0;padding:0;list-style:none}
.cite{display:block;width:100%;text-align:left;border:1px solid var(--line);background:var(--panel2);border-radius:10px;padding:7px 11px;margin:6px 0;cursor:pointer;font:inherit;color:inherit;transition:border-color .12s}
.cite:hover{border-color:var(--b4)}
.cite.active{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent-line)}
.cite .loc{font:11.5px var(--mono);color:var(--b2);display:flex;gap:6px;align-items:center}
.cite .loc::before{content:"";width:6px;height:6px;border-radius:1px;background:var(--b3);flex:none}
.cite .q{font-size:13px;color:var(--ink2);display:block;margin-top:3px}
.nocite{font:11.5px var(--mono);color:var(--dim)}

/* ---------- tables ---------- */
table.grid{border-collapse:separate;border-spacing:0;width:100%;font-size:13px;margin:6px 0}
table.grid th,table.grid td{border-bottom:1px solid var(--line);padding:9px 10px;text-align:left;vertical-align:middle}
table.grid th{font:11px var(--mono);text-transform:uppercase;letter-spacing:.08em;color:var(--dim)}
table.grid tr:hover td{background:rgba(255,255,255,.015)}
td.num,th.num{font-variant-numeric:tabular-nums;white-space:nowrap;font-family:var(--mono)}
.kv{display:grid;grid-template-columns:120px 1fr;gap:6px 14px;font-size:13px}
.kv div:nth-child(odd){font:11.5px var(--mono);text-transform:uppercase;letter-spacing:.06em;color:var(--dim);padding-top:2px}
.kv div:nth-child(even){color:var(--ink2)}
.footer{color:var(--dim);font:11.5px/1.6 var(--mono);margin-top:40px;border-top:1px solid var(--line);padding-top:12px}

/* ---------- evidence panel ---------- */
aside .head{position:sticky;top:0;background:rgba(21,22,26,.94);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);padding:13px 18px;z-index:2}
aside .head .t{font-weight:600;display:flex;align-items:center;gap:8px}
aside .head .s{font:11.5px var(--mono);color:var(--b2);margin-top:3px;word-break:break-word}
aside .body{padding:16px 18px}
.empty{color:var(--muted);padding:60px 24px;text-align:center}
.empty .em{line-height:0;color:var(--line2);margin-bottom:18px}
.pagewrap{position:relative;display:inline-block;width:100%;border:1px solid var(--line2);border-radius:10px;overflow:hidden;background:#fff}
.pagewrap img{display:block;width:100%;height:auto}
.hl{position:absolute;background:rgba(255,106,26,.30);mix-blend-mode:multiply;border-radius:2px;outline:1.5px solid rgba(255,106,26,.9)}
pre.code{margin:0;font:12.5px/1.6 var(--mono);background:var(--bg);border:1px solid var(--line);border-radius:10px;overflow:auto;padding:10px 0;color:var(--ink2)}
pre.code .ln{display:block;padding:0 14px;white-space:pre;border-left:2px solid transparent}
pre.code .ln.hit{background:var(--accent-bg);border-left-color:var(--accent);color:var(--ink)}
pre.code .n{display:inline-block;width:44px;color:var(--dim);user-select:none}
table.sheet{border-collapse:collapse;font:12px var(--mono);width:100%;color:var(--ink2)}
table.sheet td,table.sheet th{border:1px solid var(--line);padding:4px 7px;white-space:nowrap;max-width:220px;overflow:hidden;text-overflow:ellipsis}
table.sheet th{background:var(--panel2);color:var(--dim);font-weight:500}
table.sheet tr.hit td{background:var(--accent-bg);color:var(--ink)}
table.sheet td.hitcell{background:var(--accent) !important;color:#111;font-weight:700}
.quotebox{border:1px solid var(--line);border-left:3px solid var(--accent);background:var(--panel2);padding:10px 12px;margin:0 0 14px;font-size:13px;border-radius:4px 10px 10px 4px;color:var(--ink)}

/* ---------- tooltip ---------- */
#tip{position:fixed;z-index:50;pointer-events:none;max-width:340px;background:#0a0b0d;border:1px solid var(--line2);border-radius:10px;
  padding:9px 11px;font-size:12.5px;color:var(--ink2);box-shadow:0 10px 30px rgba(0,0,0,.5);opacity:0;transition:opacity .08s}
#tip.on{opacity:1}
#tip .tt{font:11.5px var(--mono);color:var(--ink);display:flex;align-items:center;gap:7px;margin-bottom:4px}

@container (max-width:820px){.map{grid-template-columns:1fr !important}.legend.side{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:0 14px}.legend.side .lt{grid-column:1/-1}}
@media (max-width:1100px){.app{grid-template-columns:210px 1fr}aside{display:none}
  .app.ev aside{display:flex;position:fixed;inset:58px 0 0 26%;z-index:5;box-shadow:-12px 0 30px rgba(0,0,0,.5)}
  .map{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>
  <div class="brand">
    <div class="mark" aria-hidden="true"><i></i><i class="e"></i><i class="o"></i><i class="e"></i><i></i><i class="e"></i><i></i><i class="e"></i><i></i></div>
    <span id="wordmark"></span>
    <span class="coll" id="coll"></span>
  </div>
  <div class="stats" id="stats"></div>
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
const CITES = [];  // index -> citation object
const vclass = v => "v-" + String(v || "").split(" ")[0];
const RUBRIC = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"};
const label = e => (e && (e.label || RUBRIC[e.verdict] || e.verdict)) || "";  // rubric label (pipeline.assign_rubric_labels)
const LCOL = {"Verified": "var(--b3)", "Contradicted": "var(--accent)", "Cannot be assessed": "var(--na)"};
const badge = e => { const l = label(e) || "—", v = (e && e.verdict) || "";
  return `<span class="badge ${vclass(l)}" title="${esc(e && e.label_basis || "")}">${esc(l)}</span>` +
         (v && RUBRIC[v] !== l ? ` <span class="meta">(detail: ${esc(v)})</span>` : ""); };
const sev = s => `<span class="badge sev-${esc(s)}">${esc(s)}</span>`;
const hot = d => /reject|major/i.test(d || "");

// ---- 5x7 dot-matrix font (each glyph: 7 rows of 5 pixels)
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
    "×":"00000 10001 01010 00100 01010 10001 00000"," ":"00000 00000 00000 00000 00000 00000 00000"};
  for (const k in g) g[k] = g[k].split(" ");
  return g;
})();
function dots(str, cell = 4, ghost = true){
  str = String(str ?? "").toUpperCase();
  let x = 0, out = "";
  for (const ch of str){
    const g = FONT[ch] || FONT[" "];
    for (let r = 0; r < 7; r++) for (let c = 0; c < 5; c++){
      const on = g[r][c] === "1";
      if (on || ghost) out += `<rect x="${x + c*cell}" y="${r*cell}" width="${cell-1}" height="${cell-1}" rx="${cell > 3 ? 1 : .5}"${on ? "" : ' class="off"'}/>`;
    }
    x += 6 * cell;
  }
  const w = Math.max(1, x - cell);
  return `<svg class="dots" viewBox="0 0 ${w} ${7*cell}" width="${w}" height="${7*cell}" fill="currentColor" role="img" aria-label="${esc(str)}">${out}</svg>`;
}
const tile = (v, l, cls = "", cell = 4) => `<div class="tile"><div class="tv ${cls}">${dots(v, cell)}</div><div class="tl">${esc(l)}</div></div>`;
const fmtN = n => (n >= 10000 ? Math.round(n / 1000) + "K" : String(n));

// ---- citations
function key(c){ return `${c.paper_id||""}|${c.source||""}|${c.page||0}|${c.quote||""}`; }
function locText(c){
  const p = [c.source];
  if (c.page) p.push("p. " + c.page);
  if (c.locator) p.push(c.locator);
  return p.filter(Boolean).join(" · ");
}
function citeList(cs, showPid){
  if (!cs || !cs.length) return `<div class="nocite">— no verifiable source location</div>`;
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
const TABLE_EXT = /\.(csv|tsv|xlsx|xls|xlsm|ods|dta|sav|parquet|feather|rda|rdata|rds)$/i;
const KINDS = [["paper", "Paper text", "var(--b1)"], ["supp", "Supplement (PDF)", "var(--b2)"],
               ["data", "Data table", "var(--b3)"], ["repro", "Reproduction script / output", "var(--b4)"],
               ["other", "Code / text file", "var(--b5)"]];
const KCOL = Object.fromEntries(KINDS.map(k => [k[0], k[2]]));
function paperCites(d){
  const seen = new Set(), cs = [];
  for (const c of allCites({claims: d.claims, review: d.review, automated_checks: (d.automated_checks || []).map(a => a.citation)}, [])){
    const k = key(c); if (seen.has(k) || !c.source) continue; seen.add(k); cs.push(c);
  }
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

// ---- honeycomb: one hexagon per verified citation, padded with empty cells into a band
function honeycomb(cs, rows = 5, R = 7.5){
  const W = Math.sqrt(3) * R, H = 1.5 * R, n = cs.length;
  const cols = Math.max(6, Math.ceil(n / rows) + 2);
  const hex = (cx, cy) => [0,1,2,3,4,5].map(i => { const a = Math.PI / 180 * (60 * i - 90);
    return `${(cx + (R - .6) * Math.cos(a)).toFixed(1)},${(cy + (R - .6) * Math.sin(a)).toFixed(1)}`; }).join(" ");
  let out = "";
  for (let col = 0; col < cols; col++) for (let r = 0; r < rows; r++){
    const idx = col * rows + r, cx = W / 2 + col * W + (r % 2) * W / 2, cy = R + r * H;
    if (idx < n){
      const c = cs[idx], i = CITES.push(c) - 1;
      out += `<polygon class="c" data-i="${i}" data-tipc="${i}" points="${hex(cx, cy)}" fill="${KCOL[c._k]}"/>`;
    } else out += `<polygon points="${hex(cx, cy)}" fill="var(--hexoff)"/>`;
  }
  const w = cols * W + W / 2, h = 2 * R + (rows - 1) * H;
  return `<svg class="hex" width="${w.toFixed(0)}" height="${h.toFixed(0)}" viewBox="0 0 ${w.toFixed(1)} ${h.toFixed(1)}">${out}</svg>`;
}
function claimHexes(d, big){
  const ev = {}; for (const e of ((d.review || {}).evidence_check || [])) ev[e.claim_id] = e;
  return `<span class="hexrow${big ? " big" : ""}">` + (d.claims || []).map(c => {
    const l = label(ev[c.id]) || "Cannot be assessed";
    return `<span class="hexi" style="background:${LCOL[l] || "var(--na)"}" data-claim="${esc(c.id)}" data-pid="${esc(d.paper_id)}" ` +
           `data-tip="${esc(c.id + " · " + l)}" data-tipb="${esc(c.statement || "")}"></span>`;
  }).join("") + `</span>`;
}
function counts(d){
  const ev = (d.review || {}).evidence_check || [];
  const n = v => ev.filter(e => label(e) === v).length;
  return {V:n("Verified"), X:n("Contradicted"), C:n("Cannot be assessed"), T:ev.length};
}

// ---- views
function renderNav(active){
  let h = `<button data-v="summary" class="${active==="summary"?"active":""}"><div class="pid">Collection overview</div>` +
          `<div class="sub">${D.dossiers.length} papers · citation map</div></button><div class="sep">Papers</div>`;
  D.dossiers.forEach((d, i) => {
    const r = (d.review||{}).recommendation || {};
    h += `<button data-v="${esc(d.paper_id)}" class="${active===d.paper_id?"active":""}"><div class="pid"><span class="n">${String(i+1).padStart(2,"0")}</span>${esc(d.paper_id)}</div>` +
         `<div class="sub">${claimHexes(d)}<span style="color:${hot(r.decision) ? "var(--accent)" : "var(--b2)"}">${esc(r.decision||"")}</span></div></button>`;
  });
  $("#nav").innerHTML = h;
  document.querySelectorAll("nav button").forEach(b => b.onclick = () => show(b.dataset.v));
}

function renderSummary(){
  const S = (D.collection || {}).summary || {};
  const run = (D.run||{}).run || (D.collection||{}).run || {};
  const tot = {V:0, X:0, C:0, T:0, P:0, cit:0, rej:0};
  for (const d of D.dossiers){
    const c = counts(d); for (const k of ["V","X","C","T"]) tot[k] += c[k];
    tot.P += ((d.review||{}).documented_problems||[]).filter(p => p.severity === "major" || p.severity === "critical").length;
    tot.cit += (d.run||{}).citations_verified || 0; tot.rej += (d.run||{}).citations_rejected || 0;
  }
  let h = `<div class="eyebrow">Collection · ${esc(D.collection_name)}</div>` +
          `<h2>Every finding, traced<span class="soft">to a verified line of its source.</span></h2>`;
  h += `<div class="tiles ticks">` + tile(D.dossiers.length, "Papers reviewed") + tile(fmtN(tot.cit), "Verified citations", "cool") +
       tile(tot.rej, "Citations rejected") + tile(tot.X + "/" + tot.T, "Claims contradicted", tot.X ? "hot" : "") +
       tile(tot.P, "Major problems", tot.P ? "hot" : "") +
       (run.seconds && !(run.reused_dossiers||[]).length ? tile(Math.round(run.seconds), "Wall-clock · seconds") : "") +
       (run.cost_usd ? tile("$" + Number(run.cost_usd).toFixed(2), "Est. cost") : "") + `</div>`;

  // citation map
  const kindN = Object.fromEntries(KINDS.map(k => [k[0], 0]));
  let bands = "";
  for (const d of D.dossiers){
    const cs = paperCites(d); for (const c of cs) kindN[c._k]++;
    bands += `<div class="band"><div class="bl" data-go="${esc(d.paper_id)}">${esc(d.paper_id)}<small>${cs.length} unique quotes</small></div>` +
             `<div>${honeycomb(cs)}</div></div>`;
  }
  h += `<div class="panel"><div class="ph"><span class="t">Citation map</span>` +
       `<span class="chip">${tot.rej ? `<b>${tot.rej}</b> rejected` : `<span class="dot"></span>All citations verified`}</span>` +
       `<span class="meta" style="margin-left:auto">one hexagon = one verbatim quote, located in its file · click to open the evidence</span></div>` +
       `<div class="map"><div class="bands">${bands}</div><div class="legend side"><div class="lt">Source of the quote</div>` +
       KINDS.map(k => `<div class="li"><span class="sw" style="background:${k[2]}"></span><span>${k[1]}</span><span>${kindN[k[0]]}</span></div>`).join("") +
       `<div class="li"><span class="sw" style="background:var(--hexoff);outline:1px solid var(--line2)"></span><span>empty</span><span></span></div></div></div></div>`;

  // labels table
  h += `<h3><span class="no">01</span> Papers and claim labels</h3><table class="grid"><tr><th>Paper</th><th>Recommendation</th><th>Claims (one hexagon each)</th><th class="num">Verified / Contradicted / Cannot</th><th class="num">Problems</th><th class="num">Citations</th></tr>`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {}, c = counts(d), run = d.run || {};
    h += `<tr><td><a href="#" data-go="${esc(d.paper_id)}">${esc(d.paper_id)}</a></td><td><span class="rec" style="font-size:13px;color:${hot(r.decision) ? "var(--accent)" : "var(--b2)"}">${esc(r.decision||"")}</span> <span class="meta">(${esc(r.confidence||"")})</span></td>` +
         `<td>${claimHexes(d)}</td><td class="num">${c.V} / ${c.X} / ${c.C}</td><td class="num">${((d.review||{}).documented_problems||[]).length}</td>` +
         `<td class="num">${run.citations_verified ?? ""} ✓${run.citations_rejected ? " / " + run.citations_rejected + " ✗" : ""}</td></tr>`;
  }
  h += `</table><div class="legend" style="display:inline-flex;gap:18px;margin-top:10px;padding:8px 12px">` +
       Object.entries(LCOL).map(([l, col]) => `<div class="li" style="padding:0"><span class="hexi" style="background:${col}"></span><span>${l}</span></div>`).join("") + `</div>`;
  if (S.overview) h += `<h3><span class="no">02</span> Overview</h3><p>${esc(S.overview)}</p>`;
  let no = S.overview ? 3 : 2;
  const sec = (title, items, f) => {
    h += `<h3><span class="no">${String(no++).padStart(2, "0")}</span> ${title}</h3>`;
    if (!items || !items.length){ h += `<div class="meta">None identified.</div>`; return; }
    for (const x of items) h += `<div class="card">${f(x)}${citeList(x.citations, true)}</div>`;
  };
  sec("Conflicting findings across papers", S.conflicting_findings, x => `${esc(x.description)} <span class="pill">${esc((x.paper_ids||[]).join(", "))}</span>`);
  sec("Studies that share data or resources", S.shared_data, x => `<b>${esc(x.resource)}</b> — ${esc(x.evidence)} <span class="pill">${esc((x.paper_ids||[]).join(", "))}</span>`);
  const ov = (D.collection||{}).overlaps || {}, oc = S.overlap_citations || {};
  h += `<h4>Deterministic overlap detection</h4>`;
  if (!Object.keys(ov).length) h += `<div class="meta">No data file (by SHA-256), cohort name or accession ID appears in more than one paper.</div>`;
  for (const [k, v] of Object.entries(ov)) h += `<div class="card"><b>${esc(k)}</b> <span class="pill">${esc(v.join(", "))}</span>${citeList(oc[k], true)}</div>`;
  sec("Common weaknesses", S.common_weaknesses, x => `${esc(x.issue)} <span class="pill">${esc((x.paper_ids||[]).join(", "))}</span>`);
  sec("Further evidence needed", S.further_evidence_needed, x => `${esc(x.need)} <span class="pill">${esc((x.paper_ids||[]).join(", "))}</span>`);
  h += `<div class="footer">Run: ${esc(run.seconds)} s · est. cost $${Number(run.cost_usd||0).toFixed(3)} · ${esc(run.papers)} papers · models ${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", ") || run.model || "")}</div>`;
  $("#main").innerHTML = h;
}

function renderPaper(d){
  const r = d.review || {}, st = d.study || {}, rec = r.recommendation || {}, c = counts(d), run = d.run || {};
  const dcc = r.data_code_check || {}, probs0 = r.documented_problems || [];
  const idx = D.dossiers.indexOf(d) + 1;
  let h = `<div class="eyebrow">Paper ${String(idx).padStart(2, "0")} / ${String(D.dossiers.length).padStart(2, "0")} · review dossier · ${esc(d.paper_id)}</div><h2>${esc(d.paper_id.replace(/_/g, " ").replace(/^\d+ /, ""))}</h2>`;
  if (d.error) h += `<div class="card" style="border-color:var(--accent)"><b>Pipeline error:</b> ${esc(d.error)}</div>`;
  for (const w of (d.ingest_warnings || [])) h += `<div class="card" style="border-color:var(--accent-line)"><b>Warning:</b> ${esc(w)}</div>`;
  h += `<div class="panel ticks reccard"><div class="rv ${hot(rec.decision) ? "hot" : ""}">${dots(rec.decision || "—", 4)}</div>` +
       `<div class="rt"><div class="eyebrow" style="margin-bottom:4px">Recommendation · confidence ${esc(rec.confidence || "")}</div>${esc(rec.rationale||"")}</div></div>`;
  h += `<div class="tiles">` + tile(c.V, "Verified", "cool") + tile(c.X, "Contradicted", c.X ? "hot" : "") + tile(c.C, "Cannot be assessed") +
       tile((dcc.verified || []).length + "/" + ((dcc.verified || []).length + (dcc.failed || []).length), "Reproduced") +
       tile(probs0.filter(p => p.severity === "major" || p.severity === "critical").length, "Major problems", "") +
       tile(run.citations_verified || 0, "Verified citations", "cool") + `</div>`;
  h += `<div class="panel"><div class="ph"><span class="t">Claims</span><span class="meta">${claimHexes(d, true)}</span>` +
       `<span class="meta" style="margin-left:auto">click a hexagon to jump to the claim</span></div>` +
       `<div class="map" style="grid-template-columns:minmax(0,1fr) 210px"><div class="bands"><div class="band" style="grid-template-columns:110px minmax(0,1fr)"><div class="bl">Citation map<small>${paperCites(d).length} unique quotes</small></div><div>${honeycomb(paperCites(d), 4)}</div></div></div>` +
       `<div class="legend side"><div class="lt">Source of the quote</div>${KINDS.map(k => `<div class="li"><span class="sw" style="background:${k[2]}"></span><span>${k[1]}</span></div>`).join("")}</div></div></div>`;
  h += `<h3><span class="no">01</span> Summary</h3><p>${esc(d.summary)}</p><div class="kv"><div>Design</div><div>${esc(st.design)}</div><div>Sample</div><div>${esc(st.population_and_sample_size)}</div><div>Data sources</div><div>${esc((st.data_sources||[]).join("; "))}</div></div>`;
  const ev = {}; for (const e of (r.evidence_check||[])) ev[e.claim_id] = e;
  h += `<h3><span class="no">02–03</span> Main claims and evidence check</h3>`;
  for (const cl of (d.claims||[])){
    const e = ev[cl.id] || {};
    h += `<div class="card" id="claim-${esc(cl.id)}"><div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap"><b style="font-family:var(--mono)">${esc(cl.id)}</b> <span class="pill">${esc(cl.importance)}</span> ${badge(e)} <span class="meta">${esc(e.confidence||"")} confidence</span></div>` +
         `<div style="margin:8px 0;font-size:14.5px">${esc(cl.statement)}</div><div class="meta">Reported: ${esc(cl.reported_numbers)}</div>${citeList(cl.citations)}`;
    if (e.rationale) h += `<h4>Assessment</h4><div style="color:var(--ink2)">${esc(e.rationale)}</div>`;
    for (const x of (e.evidence||[])) h += `<div style="margin-top:10px;color:var(--ink2)"><span class="pill">${esc(x.effect)}</span> ${esc(x.finding)}</div>${citeList(x.citations)}`;
    h += `</div>`;
  }
  h += `<h3><span class="no">04</span> Data and code check</h3>`;
  for (const [k, t] of [["verified","Verified (reproduced)"],["failed","Failed / mismatched"],["not_run","Could not be run or checked"]]){
    const items = dcc[k] || [];
    h += `<h4>${t} <span class="pill">${items.length}</span></h4>`;
    if (!items.length) h += `<div class="meta">none</div>`;
    for (const x of items){
      h += `<div class="card">${esc(x.description)}`;
      if (k !== "not_run") h += `<div class="meta" style="margin-top:4px">reported <code>${esc(x.reported_value)}</code> · reproduced <code>${esc(x.reproduced_value)}</code></div>`;
      else h += `<div class="meta">reason: ${esc(x.reason)}</div>`;
      h += citeList(x.citations) + `</div>`;
    }
  }
  const steps = d.reproduction_steps || [];
  if (steps.length){
    h += `<h4>Reproduction steps <span class="pill">${steps.length}</span></h4><table class="grid"><tr><th>#</th><th>Purpose</th><th>Script</th></tr>`;
    for (const s of steps){
      const i = CITES.push({paper_id:d.paper_id, source:s.file, page:0, locator:"", quote:""}) - 1;
      h += `<tr><td class="num">${s.step}</td><td>${esc(s.purpose)} ${s.ok?"":'<span class="badge sev-minor">error</span>'}</td><td><button class="cite" data-i="${i}" style="margin:0;padding:3px 9px"><span class="loc">${esc(s.file)}</span></button></td></tr>`;
    }
    h += `</table>`;
  }
  h += `<h3><span class="no">05</span> Reporting gaps</h3><h4>Documented problems</h4>`;
  const order = {critical:0, major:1, minor:2};
  const probs = [...probs0].sort((a,b) => (order[a.severity]??3) - (order[b.severity]??3));
  if (!probs.length) h += `<div class="meta">none documented</div>`;
  for (const p of probs) h += `<div class="card"><div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px">${sev(p.severity)} <b>${esc(p.category)}</b>${p.claim_ids&&p.claim_ids.length?` <span class="pill">affects ${esc(p.claim_ids.join(", "))}</span>`:""}</div><div style="color:var(--ink2)">${esc(p.problem)}</div>${citeList(p.citations)}</div>`;
  if ((d.automated_checks||[]).length){
    h += `<h4>Automated numeric checks</h4>`;
    for (const a of d.automated_checks) h += `<div class="card"><span class="pill">${esc(a.check)}</span> ${esc(a.detail)}${citeList([a.citation])}</div>`;
  }
  h += `<h4>Missing information</h4>`;
  if (!(r.missing_information||[]).length) h += `<div class="meta">none noted</div>`;
  for (const m of (r.missing_information||[])) h += `<div class="card">${esc(m.item)}<div class="meta" style="margin-top:4px">Why it matters: ${esc(m.why_it_matters)}</div>${(m.citations||[]).length?citeList(m.citations):""}</div>`;
  h += `<h3><span class="no">06</span> Questions for the authors</h3>`;
  (r.questions_for_authors||[]).forEach((q, i) => h += `<div class="card"><b style="font-family:var(--mono);color:var(--accent)">${String(i+1).padStart(2,"0")}</b> ${esc(q.question)}${(q.citations||[]).length?citeList(q.citations):""}</div>`);
  h += `<h3><span class="no">07</span> Recommendation</h3><div class="card"><div class="rec" style="color:${hot(rec.decision) ? "var(--accent)" : "var(--b2)"}">${esc(rec.decision||"")} <span class="meta">— confidence ${esc(rec.confidence||"")}</span></div><div style="color:var(--ink2);margin-top:4px">${esc(rec.rationale||"")}</div></div>`;
  h += `<div class="footer">${run.citations_verified||0} citations verified verbatim against the source files, ${run.citations_rejected||0} rejected and removed. ` +
       `Page numbers are PDF page indices. Run: ${esc(run.seconds)} s · est. $${Number((run.usage||{}).cost_usd||0).toFixed(3)} · ` +
       `${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", "))}` +
       `${(d.postprocessing_notes||[]).length ? "<br>Post-processing: " + esc(d.postprocessing_notes.join("; ")) : ""}</div>`;
  $("#main").innerHTML = h;
}

function emptyAside(){
  $("#aside").innerHTML = `<div class="empty"><div class="em">${dots("TRACE", 6)}</div>Click any citation or hexagon<br>to open the evidence in its source file.</div>`;
}
function showEvidence(c, btn){
  document.querySelectorAll(".cite.active, polygon.active").forEach(b => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  $("#app").classList.add("ev");
  const e = D.evidence[key(c)];
  let body = c.quote ? `<div class="quotebox">“${esc(c.quote)}”</div>` : "";
  if (!e || e.kind === "missing"){
    body += `<div class="empty">Source preview not available${e && e.error ? " (" + esc(e.error) + ")" : ""}.</div>`;
  } else if (e.kind === "pdf"){
    const p = D.pages[e.page];
    body += `<div class="pagewrap"><img src="${esc(p.img)}" alt="page ${esc(c.page)}">` +
      e.rects.map(r => `<div class="hl" style="left:${r[0]*100}%;top:${r[1]*100}%;width:${r[2]*100}%;height:${r[3]*100}%"></div>`).join("") + `</div>`;
    if (!e.rects.length) body += `<div class="meta" style="margin-top:8px">The passage was verified in the page text, but its exact position could not be drawn on the image.</div>`;
  } else if (e.kind === "text"){
    const txt = D.files[e.file] || "", off = e.offset || 0, hits = new Set(e.lines || []);
    body += `<pre class="code">` + txt.split("\n").map((l, i) => `<span class="ln${hits.has(i+1)?" hit":""}"><span class="n">${i+1+off}</span>${esc(l)}</span>`).join("") + `</pre>`;
  } else if (e.kind === "table"){
    if (!e.rows || !e.rows.length) body += `<div class="meta">${esc(e.note || "")}</div>`;
    else {
      body += `<div class="meta" style="margin-bottom:8px;font-family:var(--mono)">sheet '${esc(e.sheet)}' · ${e.nrows} rows</div><div style="overflow:auto"><table class="sheet"><tr><th></th>${e.header.map(x=>`<th>${esc(x)}</th>`).join("")}</tr>` +
        e.rows.map(row => `<tr class="${row[0]===e.row?"hit":""}"><th>${row[0]}</th>${row.slice(1).map((v,j)=>`<td class="${row[0]===e.row&&j===e.col?"hitcell":""}" title="${esc(v)}">${esc(v)}</td>`).join("")}</tr>`).join("") + `</table></div>`;
    }
  }
  $("#aside").innerHTML = `<div class="head"><div class="t"><span class="sw" style="background:var(--accent)"></span>${esc(c.paper_id)}</div><div class="s">${esc(locText(c))}${c.section && c.section !== "Front matter" ? " · § " + esc(c.section) : ""}</div></div><div class="body">${body}</div>`;
  const first = document.querySelector("#aside .hl, #aside .ln.hit, #aside tr.hit");
  const go = () => first && first.scrollIntoView({block:"center"});
  const img = document.querySelector("#aside img");
  if (img && !img.complete) img.onload = go; else go();  // the page image must be laid out before scrolling to the quote
}

let CURRENT = null;
function show(v){
  CITES.length = 0;
  if (v !== CURRENT){ emptyAside(); $("#app").classList.remove("ev"); CURRENT = v; }
  renderNav(v);
  if (v === "summary") renderSummary(); else renderPaper(D.dossiers.find(d => d.paper_id === v));
  document.querySelectorAll("[data-i]").forEach(b => b.onclick = () => showEvidence(CITES[+b.dataset.i], b));
  document.querySelectorAll("[data-go]").forEach(a => a.onclick = e => { e.preventDefault(); show(a.dataset.go); });
  document.querySelectorAll("main [data-claim]").forEach(x => x.onclick = () => {
    if (x.dataset.pid !== v) show(x.dataset.pid);
    const t = document.getElementById("claim-" + x.dataset.claim); if (t) t.scrollIntoView({behavior:"smooth", block:"start"}); });
  $("#main").scrollTop = 0;
  if (decodeURIComponent(location.hash.slice(1)) !== v) history.replaceState(null, "", "#" + encodeURIComponent(v));
}

// tooltip for hexagons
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
  const tot = D.dossiers.reduce((a, d) => a + ((d.run||{}).citations_verified||0), 0);
  const rej = D.dossiers.reduce((a, d) => a + ((d.run||{}).citations_rejected||0), 0);
  const run = (D.run||{}).run || {};
  $("#stats").innerHTML = `<span class="chip"><b>${D.dossiers.length}</b> papers</span><span class="chip">${rej ? "" : '<span class="dot"></span>'}<b>${tot}</b> verified citations${rej ? ` · <b>${rej}</b> rejected` : ""}</span>` +
    (run.seconds && !(run.reused_dossiers||[]).length ? `<span class="chip"><b>${Math.round(run.seconds)}</b> s</span>` : "") +
    (run.cost_usd ? `<span class="chip">est. <b>$${Number(run.cost_usd).toFixed(2)}</b></span>` : "");
  emptyAside();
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
