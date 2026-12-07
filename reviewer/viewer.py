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
  --bg:#f6f7f9; --panel:#ffffff; --ink:#1d2430; --muted:#5d6775; --line:#e3e6eb; --accent:#2f5bd3;
  --sup:#1f7a4a; --sup-bg:#e3f4ea; --par:#9a6200; --par-bg:#fdf0d8; --not:#b3261e; --not-bg:#fbe3e1;
  --na:#4d5663; --na-bg:#eceef1; --hl:rgba(255,210,0,.42); --hl-line:#fff3b0;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%}
body{font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;color:var(--ink);background:var(--bg)}
header{height:56px;display:flex;align-items:center;gap:18px;padding:0 20px;background:var(--panel);border-bottom:1px solid var(--line)}
header h1{font-size:16px;margin:0;font-weight:650}
header .stats{display:flex;gap:16px;color:var(--muted);font-size:13px}
header .stats b{color:var(--ink);font-variant-numeric:tabular-nums}
.app{display:grid;grid-template-columns:250px minmax(0,1fr) minmax(0,46%);height:calc(100% - 56px)}
nav{border-right:1px solid var(--line);overflow:auto;background:var(--panel);padding:10px 8px}
nav button{display:block;width:100%;text-align:left;border:0;background:none;padding:9px 10px;border-radius:8px;cursor:pointer;color:var(--ink);font:inherit}
nav button:hover{background:#f0f2f6}
nav button.active{background:#e8eefc}
nav .pid{font-weight:600;font-size:13px;word-break:break-word}
nav .sub{font-size:12px;color:var(--muted);margin-top:2px;display:flex;gap:6px;align-items:center;flex-wrap:wrap}
nav .sep{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);padding:12px 10px 4px}
main{overflow:auto;padding:22px 28px 60px}
main h2{font-size:20px;margin:0 0 4px}
main h3{font-size:15px;margin:26px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}
main h4{font-size:14px;margin:16px 0 6px}
.meta{color:var(--muted);font-size:13px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.badge{display:inline-block;font-size:12px;font-weight:600;padding:1px 8px;border-radius:999px;white-space:nowrap}
.v-Verified{color:var(--sup);background:var(--sup-bg)}
.v-Contradicted{color:var(--not);background:var(--not-bg)}
.v-Cannot{color:var(--na);background:var(--na-bg)}
.sev-critical{color:#fff;background:var(--not)}
.sev-major{color:var(--not);background:var(--not-bg)}
.sev-minor{color:var(--na);background:var(--na-bg)}
.rec{font-size:15px;font-weight:650}
.cites{margin:6px 0 0;padding:0;list-style:none}
.cite{display:block;width:100%;text-align:left;border:1px solid var(--line);background:#fbfcfd;border-radius:8px;padding:6px 9px;margin:5px 0;cursor:pointer;font:inherit;color:inherit}
.cite:hover{border-color:#b9c6ea;background:#f4f7fe}
.cite.active{border-color:var(--accent);background:#eef3ff}
.cite .loc{font-size:12px;color:var(--accent);font-weight:600}
.cite .q{font-size:13px;color:#384252;display:block;margin-top:2px}
.nocite{font-size:12px;color:var(--muted);font-style:italic}
table.grid{border-collapse:collapse;width:100%;font-size:13px;margin:6px 0}
table.grid th,table.grid td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
table.grid th{font-weight:600;color:var(--muted);font-size:12px}
td.num,th.num{font-variant-numeric:tabular-nums;white-space:nowrap}
aside{border-left:1px solid var(--line);background:var(--panel);overflow:auto;display:flex;flex-direction:column}
aside .head{position:sticky;top:0;background:var(--panel);border-bottom:1px solid var(--line);padding:12px 16px;z-index:2}
aside .head .t{font-weight:650}
aside .head .s{font-size:12px;color:var(--muted);margin-top:2px;word-break:break-word}
aside .body{padding:14px 16px}
.empty{color:var(--muted);padding:40px 20px;text-align:center}
.pagewrap{position:relative;display:inline-block;width:100%;border:1px solid var(--line);border-radius:6px;overflow:hidden;background:#fff}
.pagewrap img{display:block;width:100%;height:auto}
.hl{position:absolute;background:var(--hl);mix-blend-mode:multiply;border-radius:2px;outline:1px solid rgba(220,160,0,.6)}
pre.code{margin:0;font:12.5px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace;background:#fbfcfd;border:1px solid var(--line);border-radius:6px;overflow:auto;padding:8px 0}
pre.code .ln{display:block;padding:0 12px;white-space:pre}
pre.code .ln.hit{background:var(--hl-line)}
pre.code .n{display:inline-block;width:42px;color:#9aa3af;user-select:none}
table.sheet{border-collapse:collapse;font:12.5px ui-monospace,Consolas,monospace;width:100%}
table.sheet td,table.sheet th{border:1px solid var(--line);padding:4px 6px;white-space:nowrap;max-width:220px;overflow:hidden;text-overflow:ellipsis}
table.sheet th{background:#f3f5f8;color:var(--muted);font-weight:600}
table.sheet tr.hit td{background:var(--hl-line)}
table.sheet td.hitcell{background:#ffd84d !important;font-weight:700}
.quotebox{border-left:3px solid #e0b400;background:#fffbea;padding:8px 10px;margin:0 0 12px;font-size:13px;border-radius:0 6px 6px 0}
.pill{font-size:11px;color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:0 7px}
.kv{display:grid;grid-template-columns:110px 1fr;gap:4px 12px;font-size:13px}
.kv div:nth-child(odd){color:var(--muted)}
.bar{display:flex;height:8px;border-radius:999px;overflow:hidden;background:var(--na-bg);min-width:90px}
.bar span{display:block;height:100%}
.footer{color:var(--muted);font-size:12px;margin-top:30px;border-top:1px solid var(--line);padding-top:10px}
@media (max-width:1100px){.app{grid-template-columns:200px 1fr}aside{display:none}.app.ev aside{display:flex;position:fixed;inset:56px 0 0 30%;z-index:5;box-shadow:-8px 0 24px rgba(0,0,0,.12)}}
</style>
</head>
<body>
<header>
  <h1 id="title"></h1>
  <div class="stats" id="stats"></div>
</header>
<div class="app" id="app">
  <nav id="nav"></nav>
  <main id="main"></main>
  <aside id="aside"><div class="empty">Click any citation to see the evidence in the source file.</div></aside>
</div>
<script>
const D = __DATA__;
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const CITES = [];  // index -> citation object
const vclass = v => "v-" + String(v || "").split(" ")[0];
const RUBRIC = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"};
const label = e => (e && (e.label || RUBRIC[e.verdict] || e.verdict)) || "";  // rubric label (pipeline.assign_rubric_labels)
const badge = e => { const l = label(e) || "—", v = (e && e.verdict) || "";
  return `<span class="badge ${vclass(l)}" title="${esc(e && e.label_basis || "")}">${esc(l)}</span>` +
         (v && RUBRIC[v] !== l ? ` <span class="meta">(detail: ${esc(v)})</span>` : ""); };
const sev = s => `<span class="badge sev-${esc(s)}">${esc(s)}</span>`;

function key(c){ return `${c.paper_id||""}|${c.source||""}|${c.page||0}|${c.quote||""}`; }
function locText(c){
  const p = [c.source];
  if (c.page) p.push("p. " + c.page);
  if (c.locator) p.push(c.locator);
  return p.filter(Boolean).join(" · ");
}
function citeList(cs, showPid){
  if (!cs || !cs.length) return `<div class="nocite">no verifiable source location</div>`;
  return `<ul class="cites">` + cs.map(c => {
    const i = CITES.push(c) - 1;
    const q = (c.quote || "").length > 230 ? c.quote.slice(0, 227) + "…" : (c.quote || "");
    return `<li><button class="cite" data-i="${i}"><span class="loc">${showPid ? esc(c.paper_id) + " · " : ""}${esc(locText(c))}</span>` +
           (q ? `<span class="q">“${esc(q)}”</span>` : "") + `</button></li>`;
  }).join("") + `</ul>`;
}
function counts(d){
  const ev = (d.review || {}).evidence_check || [];
  const n = v => ev.filter(e => label(e) === v).length;
  return {V:n("Verified"), X:n("Contradicted"), C:n("Cannot be assessed"), T:ev.length};
}
function verdictBar(d){
  const c = counts(d); if (!c.T) return "";
  const seg = (n, col) => n ? `<span style="width:${100*n/c.T}%;background:${col}"></span>` : "";
  return `<div class="bar" title="Verified ${c.V} · Contradicted ${c.X} · Cannot be assessed ${c.C}">` +
    seg(c.V,"var(--sup)") + seg(c.X,"var(--not)") + seg(c.C,"#b8bec8") + `</div>`;
}

function renderNav(active){
  let h = `<button data-v="summary" class="${active==="summary"?"active":""}"><div class="pid">Collection summary</div>` +
          `<div class="sub">${D.dossiers.length} papers</div></button><div class="sep">Papers</div>`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {};
    h += `<button data-v="${esc(d.paper_id)}" class="${active===d.paper_id?"active":""}"><div class="pid">${esc(d.paper_id)}</div>` +
         `<div class="sub">${esc(r.decision||"")} ${verdictBar(d)}</div></button>`;
  }
  $("#nav").innerHTML = h;
  document.querySelectorAll("nav button").forEach(b => b.onclick = () => show(b.dataset.v));
}

function renderSummary(){
  const S = (D.collection || {}).summary || {};
  let h = `<h2>Collection summary</h2><div class="meta">${esc(D.collection_name)}</div>`;
  h += `<h3>Papers</h3><table class="grid"><tr><th>Paper</th><th>Recommendation</th><th>Labels</th><th class="num">Verified / Contradicted / Cannot</th><th class="num">Problems</th><th class="num">Citations</th></tr>`;
  for (const d of D.dossiers){
    const r = (d.review||{}).recommendation || {}, c = counts(d), run = d.run || {};
    h += `<tr><td><a href="#" data-go="${esc(d.paper_id)}">${esc(d.paper_id)}</a></td><td><span class="rec" style="font-size:13px">${esc(r.decision||"")}</span> <span class="meta">(${esc(r.confidence||"")})</span></td>` +
         `<td>${verdictBar(d)}</td><td class="num">${c.V} / ${c.X} / ${c.C}</td><td class="num">${((d.review||{}).documented_problems||[]).length}</td>` +
         `<td class="num">${run.citations_verified ?? ""} ✓ ${run.citations_rejected ? "/ " + run.citations_rejected + " ✗" : ""}</td></tr>`;
  }
  h += `</table>`;
  if (S.overview) h += `<h3>Overview</h3><p>${esc(S.overview)}</p>`;
  const sec = (title, items, f) => {
    h += `<h3>${title}</h3>`;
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
  const run = (D.run||{}).run || (D.collection||{}).run || {};
  h += `<div class="footer">Run: ${esc(run.seconds)} s · est. cost $${Number(run.cost_usd||0).toFixed(3)} · ${esc(run.papers)} papers · models ${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", ") || run.model || "")}</div>`;
  $("#main").innerHTML = h;
  document.querySelectorAll("[data-go]").forEach(a => a.onclick = e => { e.preventDefault(); show(a.dataset.go); });
}

function renderPaper(d){
  const r = d.review || {}, st = d.study || {}, rec = r.recommendation || {};
  let h = `<h2>${esc(d.paper_id)}</h2>`;
  if (d.error) h += `<div class="card" style="border-color:var(--not)"><b>Pipeline error:</b> ${esc(d.error)}</div>`;
  h += `<div class="card"><div class="rec">${esc(rec.decision||"")} <span class="meta">— confidence ${esc(rec.confidence||"")}</span></div><div style="margin-top:4px">${esc(rec.rationale||"")}</div></div>`;
  h += `<h3>1. Summary</h3><p>${esc(d.summary)}</p><div class="kv"><div>Design</div><div>${esc(st.design)}</div><div>Sample</div><div>${esc(st.population_and_sample_size)}</div><div>Data sources</div><div>${esc((st.data_sources||[]).join("; "))}</div></div>`;
  const ev = {}; for (const e of (r.evidence_check||[])) ev[e.claim_id] = e;
  h += `<h3>2. Main claims and 3. Evidence check</h3>`;
  for (const c of (d.claims||[])){
    const e = ev[c.id] || {};
    h += `<div class="card"><div><b>${esc(c.id)}</b> <span class="pill">${esc(c.importance)}</span> ${badge(e)} <span class="meta">${esc(e.confidence||"")} confidence</span></div>` +
         `<div style="margin:6px 0">${esc(c.statement)}</div><div class="meta">Reported: ${esc(c.reported_numbers)}</div>${citeList(c.citations)}`;
    if (e.rationale) h += `<h4>Assessment</h4><div>${esc(e.rationale)}</div>`;
    for (const x of (e.evidence||[])) h += `<div style="margin-top:8px"><span class="pill">${esc(x.effect)}</span> ${esc(x.finding)}</div>${citeList(x.citations)}`;
    h += `</div>`;
  }
  const dcc = r.data_code_check || {};
  h += `<h3>4. Data and code check</h3>`;
  for (const [k, t] of [["verified","Verified (reproduced)"],["failed","Failed / mismatched"],["not_run","Could not be run or checked"]]){
    const items = dcc[k] || [];
    h += `<h4>${t} <span class="pill">${items.length}</span></h4>`;
    if (!items.length) h += `<div class="meta">none</div>`;
    for (const x of items){
      h += `<div class="card">${esc(x.description)}`;
      if (k !== "not_run") h += `<div class="meta">reported: <code>${esc(x.reported_value)}</code> · reproduced: <code>${esc(x.reproduced_value)}</code></div>`;
      else h += `<div class="meta">reason: ${esc(x.reason)}</div>`;
      h += citeList(x.citations) + `</div>`;
    }
  }
  const steps = d.reproduction_steps || [];
  if (steps.length){
    h += `<h4>Reproduction steps <span class="pill">${steps.length}</span></h4><table class="grid"><tr><th>#</th><th>Purpose</th><th>Script</th></tr>`;
    for (const s of steps){
      const i = CITES.push({paper_id:d.paper_id, source:s.file, page:0, locator:"", quote:""}) - 1;
      h += `<tr><td class="num">${s.step}</td><td>${esc(s.purpose)} ${s.ok?"":'<span class="badge sev-minor">error</span>'}</td><td><button class="cite" data-i="${i}" style="margin:0;padding:2px 8px"><span class="loc">${esc(s.file)}</span></button></td></tr>`;
    }
    h += `</table>`;
  }
  h += `<h3>5. Reporting gaps</h3><h4>5a. Documented problems</h4>`;
  const order = {critical:0, major:1, minor:2};
  const probs = [...(r.documented_problems||[])].sort((a,b) => (order[a.severity]??3) - (order[b.severity]??3));
  if (!probs.length) h += `<div class="meta">none documented</div>`;
  for (const p of probs) h += `<div class="card">${sev(p.severity)} <b>${esc(p.category)}</b> ${esc(p.problem)} ${p.claim_ids&&p.claim_ids.length?`<span class="pill">affects ${esc(p.claim_ids.join(", "))}</span>`:""}${citeList(p.citations)}</div>`;
  if ((d.automated_checks||[]).length){
    h += `<h4>Automated numeric checks</h4>`;
    for (const a of d.automated_checks) h += `<div class="card"><span class="pill">${esc(a.check)}</span> ${esc(a.detail)}${citeList([a.citation])}</div>`;
  }
  h += `<h4>5b. Missing information</h4>`;
  if (!(r.missing_information||[]).length) h += `<div class="meta">none noted</div>`;
  for (const m of (r.missing_information||[])) h += `<div class="card">${esc(m.item)}<div class="meta">Why it matters: ${esc(m.why_it_matters)}</div>${(m.citations||[]).length?citeList(m.citations):""}</div>`;
  h += `<h3>6. Questions for the authors</h3>`;
  (r.questions_for_authors||[]).forEach((q, i) => h += `<div class="card"><b>${i+1}.</b> ${esc(q.question)}${(q.citations||[]).length?citeList(q.citations):""}</div>`);
  h += `<h3>7. Recommendation</h3><div class="card"><div class="rec">${esc(rec.decision||"")} <span class="meta">— confidence ${esc(rec.confidence||"")}</span></div><div>${esc(rec.rationale||"")}</div></div>`;
  const run = d.run || {};
  h += `<div class="footer">${run.citations_verified||0} citations verified verbatim against the source files, ${run.citations_rejected||0} rejected and removed. ` +
       `Page numbers are PDF page indices. Run: ${esc(run.seconds)} s · est. $${Number((run.usage||{}).cost_usd||0).toFixed(3)} · ` +
       `${esc(Object.entries(run.models_used||{}).map(([m,n])=>m+" ×"+n).join(", "))}` +
       `${(d.postprocessing_notes||[]).length ? "<br>Post-processing: " + esc(d.postprocessing_notes.join("; ")) : ""}</div>`;
  $("#main").innerHTML = h;
}

function showEvidence(c, btn){
  document.querySelectorAll(".cite.active").forEach(b => b.classList.remove("active"));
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
    if (!e.rects.length) body += `<div class="meta" style="margin-top:6px">The passage was verified in the page text, but its exact position could not be drawn on the image.</div>`;
  } else if (e.kind === "text"){
    const txt = D.files[e.file] || "", off = e.offset || 0, hits = new Set(e.lines || []);
    body += `<pre class="code">` + txt.split("\n").map((l, i) => `<span class="ln${hits.has(i+1)?" hit":""}"><span class="n">${i+1+off}</span>${esc(l)}</span>`).join("") + `</pre>`;
  } else if (e.kind === "table"){
    if (!e.rows || !e.rows.length) body += `<div class="meta">${esc(e.note || "")}</div>`;
    else {
      body += `<div class="meta" style="margin-bottom:6px">sheet '${esc(e.sheet)}' · ${e.nrows} rows</div><div style="overflow:auto"><table class="sheet"><tr><th></th>${e.header.map(x=>`<th>${esc(x)}</th>`).join("")}</tr>` +
        e.rows.map(row => `<tr class="${row[0]===e.row?"hit":""}"><th>${row[0]}</th>${row.slice(1).map((v,j)=>`<td class="${row[0]===e.row&&j===e.col?"hitcell":""}" title="${esc(v)}">${esc(v)}</td>`).join("")}</tr>`).join("") + `</table></div>`;
    }
  }
  $("#aside").innerHTML = `<div class="head"><div class="t">${esc(c.paper_id)}</div><div class="s">${esc(locText(c))}${c.section && c.section !== "Front matter" ? " · § " + esc(c.section) : ""}</div></div><div class="body">${body}</div>`;
  const first = document.querySelector("#aside .hl, #aside .ln.hit, #aside tr.hit");
  if (first) first.scrollIntoView({block:"center"});
}

function show(v){
  CITES.length = 0;
  renderNav(v);
  if (v === "summary") renderSummary(); else renderPaper(D.dossiers.find(d => d.paper_id === v));
  document.querySelectorAll(".cite").forEach(b => b.onclick = () => showEvidence(CITES[+b.dataset.i], b));
  $("#main").scrollTop = 0;
  if (decodeURIComponent(location.hash.slice(1)) !== v) history.replaceState(null, "", "#" + encodeURIComponent(v));
}

(function init(){
  $("#title").textContent = "Review dossiers — " + D.collection_name;
  const tot = D.dossiers.reduce((a, d) => a + ((d.run||{}).citations_verified||0), 0);
  const rej = D.dossiers.reduce((a, d) => a + ((d.run||{}).citations_rejected||0), 0);
  const run = (D.run||{}).run || {};
  $("#stats").innerHTML = `<span><b>${D.dossiers.length}</b> papers</span><span><b>${tot}</b> verified citations</span><span><b>${rej}</b> rejected</span>` +
    (run.seconds && !(run.reused_dossiers||[]).length ? `<span><b>${Math.round(run.seconds)}</b> s</span>` : "") +
    (run.cost_usd ? `<span>est. <b>$${Number(run.cost_usd).toFixed(2)}</b></span>` : "");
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
