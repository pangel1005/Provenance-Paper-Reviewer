"""Resources a paper itself cites: datasets (accession numbers), code repositories, archives, supplementary
materials and data-availability statements.

Rule 5(a)(ii) of the competition lets a system obtain the data, code and materials that the paper itself cites;
rule 5(b) forbids looking for other people's assessments of the paper. So:

* `cited_resources(bundle)` finds, offline, every resource the paper's own text names, where it is named
  (a verifiable page and quote) and whether the paper folder already holds it.
* `fetch_cited(...)` downloads only those, and only from public archives whose address is in the paper
  (GitHub, GitLab, Bitbucket, Zenodo, Figshare, OSF, GEO). No search engine, no other site, size-capped; anything
  that needs an account (dbGaP, EGA, Synapse) is listed, not fetched. The model never gets network access.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from .ingest import PaperBundle

# kind, regex, access, label
PATTERNS = [
    ("GEO", r"\bG(?:SE|DS)\d{1,8}\b", "public", "GEO dataset"),
    ("SRA/ENA", r"\b(?:SRP|SRX|SRR|ERP|ERX|DRP|PRJNA|PRJEB|PRJDB)\d{4,9}\b", "public", "sequence archive"),
    ("ArrayExpress", r"\bE-[A-Z]{4}-\d{1,6}\b", "public", "ArrayExpress dataset"),
    ("PRIDE", r"\bPXD\d{6}\b", "public", "proteomics dataset"),
    ("dbGaP", r"\bphs\d{6}(?:\.v\d+\.p\d+)?", "controlled", "dbGaP study (controlled access)"),
    ("EGA", r"\bEGA[SDC]\d{11}\b", "controlled", "EGA dataset (controlled access)"),
    ("Synapse", r"\bsyn\d{6,9}\b", "registration", "Synapse dataset (account required)"),
    ("GitHub", r"github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "public", "code repository"),
    ("GitLab", r"gitlab\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "public", "code repository"),
    ("Bitbucket", r"bitbucket\.org/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "public", "code repository"),
    ("Zenodo", r"(?:zenodo\.org/records?/\d+|10\.5281/zenodo\.\d+)", "public", "Zenodo archive"),
    ("Figshare", r"(?:10\.6084/m9\.figshare\.\d+|figshare\.com/articles/(?:[^\s/]+/)*\d{5,})", "public", "Figshare archive"),
    ("Dryad", r"10\.5061/dryad\.[A-Za-z0-9]+", "public", "Dryad archive"),
    ("OSF", r"osf\.io/[a-z0-9]{5}\b", "public", "OSF project"),
]
SUPP_RX = r"\b(?:Supplementa(?:ry|l)\s+(?:Tables?|Figures?|Data|Information|Materials?|Methods|Notes?|Files?)|Tables?\s+S\d+|Figs?\.?\s+S\d+|Figures?\s+S\d+|Data\s+S\d+)\b"
REQUEST_RX = r"(?:upon|on)\s+(?:reasonable\s+)?request|available\s+from\s+the\s+(?:corresponding\s+)?authors?"
FETCHABLE = {"GitHub", "GitLab", "Bitbucket", "Zenodo", "Figshare", "OSF", "GEO"}
UA = {"User-Agent": "provenance-paper-reviewer/1.0 (fetches resources cited by a paper)"}


def _pages(b: PaperBundle):
    for doc in b.all_pdfs():
        for pno, raw in enumerate(doc.pages, start=1):
            yield doc, pno, re.sub(r"\s+", " ", raw)


def _norm_id(kind: str, v: str) -> str:
    v = v.rstrip(".,;:)]")
    if kind in ("GitHub", "GitLab", "Bitbucket"):
        v = re.sub(r"\.git$", "", v)
    return v


def _cite(b: PaperBundle, doc, pno: int, text: str, m: re.Match) -> dict:
    words_before = text[:m.start()].split()[-10:]
    words_after = text[m.end():].split()[:10]
    return {"paper_id": b.paper_id, "source": doc.rel_path, "page": pno, "locator": "",
            "quote": " ".join(words_before + [m.group(0)] + words_after)}


def _supplied(b: PaperBundle, ident: str) -> list[str]:
    """Files of the folder whose path names the resource (e.g. GSE12345_series_matrix.txt, cited/GitHub_x_y/...)."""
    keys = {ident.lower(), ident.split("/")[-1].lower(), ident.lower().replace("/", "_")}
    keys = {k for k in keys if len(k) >= 4}
    paths = [f.rel_path for f in b.data_files] + [d.rel_path for d in b.other_pdfs]
    return [p for p in paths if any(k in p.lower() for k in keys)][:5]


def cited_resources(b: PaperBundle) -> list[dict]:
    """Every resource the paper names, once, with the first place it is named (the body before the title page)."""
    found: dict = {}
    for doc, pno, text in _pages(b):
        for kind, rx, access, label in PATTERNS:
            for m in re.finditer(rx, text, re.I if kind in ("GitHub", "GitLab", "Bitbucket", "Zenodo", "Figshare", "OSF", "Dryad") else 0):
                ident = m.group(0)
                if ident.endswith("-"):  # an address broken at a hyphen at the end of a line goes on in the next word
                    nx = re.match(r"\s+([A-Za-z0-9_.-]+)", text[m.end():])
                    if nx:
                        ident += nx.group(1)
                ident = _norm_id(kind, ident)
                k = (kind, ident.lower())
                body = (doc is b.main_pdf, pno >= 2)
                if k not in found or (body > found[k]["_rank"]):
                    found[k] = {"kind": kind, "id": ident, "label": label, "access": access, "_rank": body,
                                "citation": _cite(b, doc, pno, text, m)}
    out = []
    for r in found.values():
        r.pop("_rank")
        files = _supplied(b, r["id"])
        r["in_folder"] = files
        r["status"] = ("fetched" if any(f.startswith("cited/") for f in files) else "in folder") if files else "not found by name"
        out.append(r)
    # supplementary materials and data-availability statements
    supp = [(doc, pno, text, m) for doc, pno, text in _pages(b) if doc is b.main_pdf for m in re.finditer(SUPP_RX, text, re.I)]
    if supp:
        doc, pno, text, m = supp[0]
        have = [d.rel_path for d in b.other_pdfs] + [f.rel_path for f in b.data_files]
        out.append({"kind": "Supplementary", "id": f"{len(supp)} mention(s)", "label": "supplementary materials", "access": "publisher",
                    "citation": _cite(b, doc, pno, text, m), "in_folder": have[:5],
                    "status": "in folder" if have else "not supplied"})
    for doc, pno, text in _pages(b):
        m = re.search(REQUEST_RX, text, re.I)
        if m and doc is b.main_pdf:
            out.append({"kind": "On request", "id": "data or code on request", "label": "available from the authors on request",
                        "access": "on request", "citation": _cite(b, doc, pno, text, m), "in_folder": [], "status": "not supplied"})
            break
    order = {"in folder": 1, "fetched": 1, "not found by name": 0, "not supplied": 0}
    return sorted(out, key=lambda r: (order.get(r["status"], 2), r["kind"], r["id"]))


def prompt_block(res: list[dict]) -> str:
    """What the reviewer is told: the resources the paper cites and which of them are in the folder."""
    if not res:
        return ""
    lines = ["=== RESOURCES THE PAPER CITES (found by code in the paper's text; status checked against the folder) ===",
             "Use it for the data/code check and 'missing information'. 'not found by name' means no file in the folder "
             "carries the identifier: the data files listed above may still come from it, so check them before calling "
             "it missing. A resource that is truly absent could not be examined: claims resting only on it are 'Cannot "
             "be assessed', not contradicted. 'fetched' files were downloaded from the public archive the paper names "
             "and sit under cited/."]
    for r in res[:40]:
        where = f"; in the folder as {', '.join(r['in_folder'][:3])}" if r["in_folder"] else ""
        lines.append(f"- {r['kind']} {r['id']} ({r['label']}, {r['access']}): {r['status']}{where} "
                     f"[named on {r['citation']['source']} p.{r['citation']['page']}]")
    return "\n".join(lines)


# ---------------------------------------------------------------- fetching (only with --fetch-cited)

class _Budget:
    def __init__(self, max_bytes: int, seconds: float):
        self.left, self.until = max_bytes, time.time() + seconds

    def ok(self, n: int = 0) -> bool:
        return self.left - n > 0 and time.time() < self.until


def _get(url: str, timeout: float = 30) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read(2_000_000)


def _download(url: str, dest: Path, budget: _Budget, max_file: int, log) -> int:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=45) as r:
        size = int(r.headers.get("Content-Length") or 0)
        if size and (size > max_file or not budget.ok(size)):
            log(f"    skipped {dest.name}: {size / 1e6:.0f} MB is over the size limit")
            return 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        with open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > max_file or not budget.ok(n):
                    f.close()
                    dest.unlink(missing_ok=True)
                    log(f"    stopped {dest.name}: over the size limit")
                    return 0
                f.write(chunk)
    budget.left -= n
    return n


def _safe(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")[:80] or "file"


def _files_for(r: dict) -> list[tuple[str, str]]:
    """(url, file name) pairs to download for one resource; [] when it cannot be fetched."""
    kind, ident = r["kind"], r["id"]
    if kind in ("GitHub", "GitLab", "Bitbucket"):
        owner, repo = ident.split("/", 1)[1].split("/")[:2]
        url = {"GitHub": f"https://codeload.github.com/{owner}/{repo}/zip/HEAD",
               "GitLab": f"https://gitlab.com/{owner}/{repo}/-/archive/HEAD/{repo}-HEAD.zip",
               "Bitbucket": f"https://bitbucket.org/{owner}/{repo}/get/HEAD.zip"}[kind]
        return [(url, f"{repo}.zip")]
    if kind == "Zenodo":
        rid = re.findall(r"\d+", ident)[-1]
        meta = json.loads(_get(f"https://zenodo.org/api/records/{rid}"))
        return [(f["links"]["self"], f["key"]) for f in meta.get("files", []) if f.get("links", {}).get("self")]
    if kind == "Figshare":
        aid = re.findall(r"\d+", ident)[-1]
        meta = json.loads(_get(f"https://api.figshare.com/v2/articles/{aid}/files"))
        return [(f["download_url"], f["name"]) for f in meta if f.get("download_url")]
    if kind == "OSF":
        node = ident.rsplit("/", 1)[-1]
        meta = json.loads(_get(f"https://api.osf.io/v2/nodes/{node}/files/osfstorage/"))
        return [(f["links"]["download"], f["attributes"]["name"]) for f in meta.get("data", [])
                if f.get("attributes", {}).get("kind") == "file" and f.get("links", {}).get("download")]
    if kind == "GEO" and ident.upper().startswith("GSE"):
        acc = ident.upper()
        base = f"https://ftp.ncbi.nlm.nih.gov/geo/series/GSE{acc[3:-3]}nnn/{acc}/"  # GSE1 -> GSEnnn, GSE12345 -> GSE12nnn
        out = []
        for sub in ("matrix/", "suppl/"):
            try:
                html = _get(base + sub).decode("utf-8", "replace")
            except Exception:
                continue
            for name in re.findall(r'href="([^"/?][^"]*)"', html):
                if not name.startswith(("http", "/")) and acc.lower() in name.lower():
                    out.append((base + sub + name, urllib.parse.unquote(name)))
        return out
    return []


def fetch_cited(paper_dir: Path, res: list[dict], dest: Path, log=print, max_bytes: int = 300_000_000,
                max_file: int = 80_000_000, seconds: float = 240) -> list[dict]:
    """Download the not-supplied, fetchable resources into dest/<kind>_<id>/; returns what was fetched."""
    budget, got = _Budget(max_bytes, seconds), []
    for r in res:
        if r["kind"] not in FETCHABLE or r["status"] != "not found by name" or not budget.ok():
            continue
        folder = dest / _safe(f"{r['kind']}_{r['id'].split('/', 1)[-1] if '/' in r['id'] else r['id']}")
        try:
            files = _files_for(r)
        except Exception as e:
            log(f"  [{paper_dir.name}] {r['kind']} {r['id']}: not reachable ({type(e).__name__})")
            continue
        if not files:
            log(f"  [{paper_dir.name}] {r['kind']} {r['id']}: no downloadable file listed")
        n_ok = 0
        for url, name in files[:40]:
            if not url.startswith("https://") or not budget.ok():
                continue
            try:
                n = _download(url, folder / _safe(name), budget, max_file, lambda m: log(f"  [{paper_dir.name}] {m.strip()}"))
            except Exception as e:
                log(f"  [{paper_dir.name}] {name}: download failed ({type(e).__name__})")
                continue
            if n:
                n_ok += 1
                got.append({"kind": r["kind"], "id": r["id"], "file": str((folder / _safe(name)).relative_to(dest.parent)).replace("\\", "/"),
                            "url": url, "bytes": n})
        if n_ok:
            log(f"  [{paper_dir.name}] fetched {n_ok} file(s) for {r['kind']} {r['id']}")
    for g in got:  # archives are unpacked too, so their scripts and tables are read like supplied files
        p = dest.parent / g["file"]
        if p.suffix.lower() == ".gz" and not p.name.lower().endswith(".tar.gz"):
            try:
                import gzip
                with gzip.open(p) as src, open(p.with_suffix(""), "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                p.unlink()
                g["file"] = g["file"][:-3]
            except Exception:
                pass
        elif p.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(p) as z:
                    if sum(i.file_size for i in z.infolist()) < max_file * 2:
                        root = p.with_suffix("")
                        for i in z.infolist():
                            target = (root / i.filename).resolve()
                            if root.resolve() in target.parents and not i.is_dir():
                                target.parent.mkdir(parents=True, exist_ok=True)
                                with z.open(i) as src, open(target, "wb") as out:
                                    shutil.copyfileobj(src, out)
                p.unlink()
                g["file"] = g["file"][:-4] + "/"
            except Exception:
                pass
    return got


def _link_tree(src: Path, dst: Path):
    """Mirror a paper folder without copying its bytes where the disk allows (hard links), else copy."""
    for f in src.rglob("*"):
        rel = f.relative_to(src)
        t = dst / rel
        if f.is_dir():
            t.mkdir(parents=True, exist_ok=True)
            continue
        t.parent.mkdir(parents=True, exist_ok=True)
        if t.exists():
            continue
        try:
            os.link(f, t)
        except OSError:
            shutil.copy2(f, t)


def needs_fetch(folder: Path, mode: str) -> bool:
    """auto: only a paper whose folder holds nothing but PDFs (and a README) - the case the organisers describe,
    where the data and code must come from what the paper cites. all: every paper."""
    if mode == "all":
        return True
    if mode != "auto":
        return False
    files = [f for f in folder.rglob("*") if f.is_file() and not f.name.startswith(".")]
    return all(f.suffix.lower() == ".pdf" or f.stem.lower().startswith("readme") for f in files)


def prepare_cited_collection(folders: list[Path], out_root: Path, mode: str, log=print) -> tuple[list[Path], dict]:
    """With --fetch-cited: for the papers that need it, a mirror of the paper folder plus cited/ with what the
    paper cites, under out_root/_with_cited/. Returns the folders to review and what was fetched per paper."""
    from .ingest import load_paper
    todo = [f for f in folders if needs_fetch(f, mode)]
    if not todo:
        return folders, {}
    log(f"Fetching resources cited by {len(todo)} paper(s) (rule 5(a)(ii): only what the paper names; public archives)")
    mirror_root, fetched, result = out_root / "_with_cited", {}, []
    for f in folders:
        if f not in todo:
            result.append(f)
            continue
        try:
            res = cited_resources(load_paper(f))
            dst = mirror_root / f.name
            got = fetch_cited(f, res, dst / "cited", log)
            if got:
                _link_tree(f, dst)
                fetched[f.name] = got
                result.append(dst)
            else:
                log(f"  [{f.name}] nothing fetched (no public archive named, or none reachable)")
                result.append(f)
        except Exception as e:
            log(f"  [{f.name}] fetching skipped: {type(e).__name__}: {e}")
            result.append(f)
    return result, fetched
