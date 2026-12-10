"""Make a copy of a collection with deliberately planted errors, to measure recall of the reviewer.

Provenance · AI Robotix Hackathon 2026 · pangel1005 · MIT
"""
import argparse
import json
import shutil
from pathlib import Path

import pymupdf


def edit_pdf(path: Path, find: str, replace: str, page_no: int | None):
    doc = pymupdf.open(path)
    n = 0
    pages = [doc[page_no - 1]] if page_no else list(doc)
    for page in pages:
        todo = []
        for rect in page.search_for(find):
            spans = [s for b in page.get_text("dict", clip=rect)["blocks"] for l in b.get("lines", []) for s in l["spans"]]
            cy = (rect.y0 + rect.y1) / 2
            spans.sort(key=lambda s: abs((s["bbox"][1] + s["bbox"][3]) / 2 - cy))
            size = spans[0]["size"] if spans else 9
            origin = (rect.x0, spans[0]["origin"][1]) if spans else (rect.x0, rect.y1 - 2)
            h = rect.height
            page.add_redact_annot(pymupdf.Rect(rect.x0, rect.y0 + 0.25 * h, rect.x1, rect.y1 - 0.25 * h))
            todo.append((origin, size))
            n += 1
        if todo:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
            for (x, y), size in todo:
                fs = size * min(1.0, len(find) / max(len(replace), 1)) * 0.95
                page.insert_text((x, y), replace, fontsize=fs, fontname="helv")
    out = path.with_suffix(".tmp.pdf")
    doc.save(out, garbage=3, deflate=True)
    doc.close()
    out.replace(path)
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--spec", required=True)
    a = ap.parse_args()
    src, dst = Path(a.src), Path(a.dst)
    spec = json.loads(Path(a.spec).read_text(encoding="utf-8"))
    papers = sorted({e["paper"] for e in spec})
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for p in papers:
        shutil.copytree(src / p, dst / p)
    key = []
    for e in spec:
        f = dst / e["paper"] / e["file"]
        if f.suffix.lower() == ".pdf":
            n = edit_pdf(f, e["find"], e["replace"], e.get("page"))
        else:
            t = f.read_text(encoding="utf-8")
            n = t.count(e["find"])
            f.write_text(t.replace(e["find"], e["replace"]), encoding="utf-8")
        print(f"{e['paper']}/{e['file']}: '{e['find']}' -> '{e['replace']}' ({n} occurrence(s))")
        key.append({**e, "occurrences": n})
    (dst.parent / "planted_answer_key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
