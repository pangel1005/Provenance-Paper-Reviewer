"""Re-check a finished run without any model call: every citation of every dossier and of the collection summary is
looked up again, word for word, in the file it names (on the page it names, for a PDF), and the input files are
compared with the SHA-256 fingerprints the run recorded.

    python run_review.py --collection <papers> --out <run folder> --audit
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .ingest import load_paper
from .locate import CitationResolver

SKIP_DIRS = {".git", "__MACOSX", "__pycache__"}


def fingerprints(folder: Path) -> dict:
    """{relative path: sha256} of every file in a paper folder (hidden and system folders skipped)."""
    out = {}
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(folder).parts):
            continue
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        out[p.relative_to(folder).as_posix()] = h.hexdigest()
    return out


def _citations(obj, path=""):
    """(where, citation) for every citation dict (one with a quote and a source) in a dossier or summary."""
    if isinstance(obj, dict):
        if isinstance(obj.get("quote"), str) and "source" in obj:
            yield path, obj
            return
        for k, v in obj.items():
            yield from _citations(v, f"{path}.{k}" if path else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _citations(v, f"{path}[{i}]")


def _paper_folder(collection: Path, out_root: Path, pid: str, cited: bool = True) -> Path | None:
    """The folder the run read for this paper: its copy completed with fetched cited files, if any (for citations),
    else the paper folder in the collection, or the collection itself when it is a single paper."""
    cands = ([out_root / "_with_cited" / pid] if cited else []) + [collection / pid]
    for cand in cands:
        if cand.is_dir():
            return cand
    return collection if collection.name == pid and collection.is_dir() else None


def audit_run(collection: Path, out_root: Path, log=print) -> dict:
    collection, out_root = Path(collection).resolve(), Path(out_root).resolve()
    report_path = out_root / "run_report.json"
    recorded = {}
    if report_path.is_file():
        recorded = json.loads(report_path.read_text(encoding="utf-8")).get("inputs", {}) or {}
    resolvers: dict[str, CitationResolver] = {}

    def resolver(pid: str) -> CitationResolver | None:
        if pid not in resolvers:
            folder = _paper_folder(collection, out_root, pid)
            resolvers[pid] = CitationResolver(load_paper(folder), out_root / pid / "repro") if folder else None
        return resolvers[pid]

    result = {"citations": 0, "verified": 0, "exact": 0, "approximate": 0, "failed": [], "files_checked": 0,
              "files_changed": [], "files_missing": [], "papers": {}}

    def check(pid: str, where: str, c: dict, bucket: dict):
        result["citations"] += 1
        bucket["citations"] += 1
        res = resolver(pid)
        r = res.resolve(dict(c)) if res else None
        same_page = r is not None and (not str(r.source).lower().endswith(".pdf") or not c.get("page")
                                       or r.page == c.get("page"))
        if r is not None and r.ok and same_page:
            result["verified"] += 1
            bucket["verified"] += 1
            result["exact" if r.status in ("exact", "file_only") else "approximate"] += 1
        else:
            why = "paper folder not found" if r is None else (r.status if not r.ok else f"found on p. {r.page}, cited p. {c.get('page')}")
            result["failed"].append({"paper_id": pid, "where": where, "source": c.get("source"), "page": c.get("page"),
                                     "quote": (c.get("quote") or "")[:200], "why": why})

    for dpath in sorted(out_root.glob("*/dossier.json")):
        pid = dpath.parent.name
        d = json.loads(dpath.read_text(encoding="utf-8"))
        bucket = result["papers"].setdefault(pid, {"citations": 0, "verified": 0})
        for where, c in _citations({k: v for k, v in d.items() if k not in ("citation_audit", "run")}):
            check(c.get("paper_id") or pid, where, c, bucket)
    summ = out_root / "collection_summary.json"
    if summ.is_file():
        s = json.loads(summ.read_text(encoding="utf-8"))
        bucket = result["papers"].setdefault("(collection summary)", {"citations": 0, "verified": 0})
        for where, c in _citations({"summary": s.get("summary"), "overlaps": s.get("overlaps")}):
            if c.get("paper_id"):
                check(c["paper_id"], where, c, bucket)

    for pid, files in recorded.items():
        folder = _paper_folder(collection, out_root, pid, cited=False)
        now = fingerprints(folder) if folder else {}
        for rel, sha in files.items():
            result["files_checked"] += 1
            if rel not in now:
                result["files_missing"].append(f"{pid}/{rel}")
            elif now[rel] != sha:
                result["files_changed"].append(f"{pid}/{rel}")
    result["ok"] = not result["failed"] and not result["files_changed"] and not result["files_missing"]
    (out_root / "citation_recheck.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")

    log(f"Citations re-checked without a model: {result['verified']} / {result['citations']} found again in the cited "
        f"file ({result['exact']} word for word, {result['approximate']} after normalising hyphens and line breaks)")
    for pid, b in result["papers"].items():
        log(f"  {pid}: {b['verified']} / {b['citations']}")
    for f in result["failed"][:20]:
        log(f"  NOT FOUND [{f['paper_id']}] {f['where']}: {f['source']} p.{f['page']} ({f['why']}): \"{f['quote'][:90]}\"")
    if recorded:
        log(f"Input files: {result['files_checked']} compared with the run's SHA-256 fingerprints; "
            f"{len(result['files_changed'])} changed, {len(result['files_missing'])} missing")
        for f in (result["files_changed"] + result["files_missing"])[:20]:
            log(f"  differs: {f}")
    else:
        log("Input files: this run recorded no fingerprints (runs from Dec 9 evening onwards do)")
    log(f"Report: {out_root / 'citation_recheck.json'}")
    return result
