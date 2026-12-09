"""Readers for the data/document formats a paper folder may contain, from any scientific field.

Every tabular reader returns {sheet_name: DataFrame} with header=None semantics (row 1 of the "sheet" is the
first row of the file, column names included), so that cell coordinates are the same in the profile the model
sees and in the citation verifier.
"""
from __future__ import annotations

import json
import re
import zipfile
from functools import lru_cache
from pathlib import Path

TABLE_EXT = {".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".ods", ".dta", ".sav", ".parquet", ".feather"}
RDATA_EXT = {".rda", ".rdata", ".rds"}
DOC_EXT = {".docx"}
ARCHIVE_EXT = {".zip"}


def _with_header_row(df):
    import pandas as pd
    head = pd.DataFrame([list(map(str, df.columns))], columns=range(df.shape[1]))
    df = df.copy()
    for c in df.columns:  # SPSS/Stata store integers as floats: print 91, not 91.0
        s = df[c]
        if pd.api.types.is_float_dtype(s) and s.notna().any() and (s.dropna() % 1 == 0).all():
            df[c] = s.astype("Int64")
    body = df.astype(str).replace({"<NA>": "", "nan": ""})
    body.columns = range(df.shape[1])
    return pd.concat([head, body], ignore_index=True)


def load_tables(path: str | Path) -> dict:
    """read_tables, cached per process: ingest, citation checks, number audit and the viewer all read the same
    workbooks, and a large one takes seconds to parse. Callers must not modify the returned DataFrames."""
    return _load_tables_cached(str(Path(path).resolve()))


def _read_delimited(path: str, ext: str):
    """A .csv/.tsv file as text cells, every row kept. The delimiter is the one most lines agree on (a "CSV" from a
    European spreadsheet uses ";"). pandas reads the regular case; a file with a title line above the table or with
    rows of different lengths, where pandas would stop or silently drop rows, is read row by row instead."""
    import csv
    import io
    import pandas as pd
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        head = [l for l in fh.read(200_000).splitlines() if l.strip()][:60]
    sep = "\t" if ext == ".tsv" else ","
    if head:
        def score(d):  # lines that split, and how alike their field counts are
            n = sorted(l.count(d) for l in head)
            return (n[len(n) // 2] > 0, sum(x == n[len(n) // 2] for x in n) if n[len(n) // 2] else 0, d == sep)
        sep = max(("\t", ",", ";", "|"), key=score) if score(sep)[0] is False or ext == ".csv" else sep
    try:
        return pd.read_csv(path, sep=sep, header=None, dtype=str, keep_default_na=False, on_bad_lines="error",
                           encoding_errors="replace", encoding="utf-8-sig")
    except Exception:
        csv.field_size_limit(2 ** 31 - 1)
        with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            rows = [r for r in csv.reader(io.StringIO(fh.read()), delimiter=sep) if any(c.strip() for c in r)]
        width = max((len(r) for r in rows), default=0)
        return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=str)


def read_tables(path: str | Path) -> dict:
    import pandas as pd
    path = str(path)
    ext = Path(path).suffix.lower()
    if ext in (".csv", ".tsv"):
        return {"(csv)": _read_delimited(path, ext)}
    if ext in RDATA_EXT:
        import pyreadr
        return {k: _with_header_row(v) for k, v in pyreadr.read_r(path).items()}
    if ext == ".dta":
        return {"(stata)": _with_header_row(pd.read_stata(path, convert_categoricals=False))}
    if ext == ".sav":
        return {"(spss)": _with_header_row(pd.read_spss(path, convert_categoricals=False))}
    if ext == ".parquet":
        return {"(parquet)": _with_header_row(pd.read_parquet(path))}
    if ext == ".feather":
        return {"(feather)": _with_header_row(pd.read_feather(path))}
    if ext == ".json":
        return {"(json)": _with_header_row(json_table(path))}
    engine = "xlrd" if ext == ".xls" else ("odf" if ext == ".ods" else None)
    if ext in (".xlsx", ".xlsm"):
        from .xlsx_cache import install
        install()  # the sheets parsed here are stored for the reproduction scripts (same values, read once)
    if ext in (".xlsx", ".xlsm") and Path(path).stat().st_size > PARALLEL_XLSX_BYTES:
        try:
            return _read_xlsx_parallel(path)
        except Exception:  # any problem: the plain sequential read below
            pass
    return pd.read_excel(path, sheet_name=None, header=None, dtype=str, engine=engine)


PARALLEL_XLSX_BYTES = 3_000_000


def _read_sheet(path: str, sheet: str):
    import pandas as pd

    from .xlsx_cache import install
    install()  # runs in a worker process: store this sheet for the reproduction scripts
    return pd.read_excel(path, sheet_name=sheet, header=None, dtype=str)


def _read_xlsx_parallel(path: str) -> dict:
    """A large workbook parses sheet by sheet in separate processes (openpyxl is pure Python and CPU-bound, so
    threads do not help): a 24 MB, 9-sheet supplement drops from ~30 s to a few seconds."""
    import multiprocessing as mp
    import os
    from concurrent.futures import ProcessPoolExecutor

    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True)
    sheets = list(wb.sheetnames)
    wb.close()
    if len(sheets) < 2:
        raise ValueError("single sheet")
    workers = min(len(sheets), os.cpu_count() or 2, 8)
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn")) as ex:
        frames = list(ex.map(_read_sheet, [path] * len(sheets), sheets))
    return dict(zip(sheets, frames))


def json_table(path: str | Path):
    """A JSON file that is a list of records (or {key: list of records}) as a DataFrame; raises otherwise."""
    import pandas as pd
    obj = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    if isinstance(obj, dict):
        lists = [v for v in obj.values() if isinstance(v, list) and v and isinstance(v[0], dict)]
        if len(lists) == 1:
            obj = lists[0]
    if isinstance(obj, list) and obj and all(isinstance(r, dict) for r in obj[:50]):
        return pd.json_normalize(obj)
    raise ValueError("not a list of records")


def docx_text(path: str | Path) -> str:
    """Plain text of a Word document, one paragraph per line (tables row by row, cells separated by ' | ')."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    out = []
    for m in re.finditer(r"<w:(p|tr)[ >].*?</w:\1>", xml, flags=re.S):
        block = m.group(0)
        if m.group(1) == "tr":
            cells = re.findall(r"<w:tc[ >].*?</w:tc>", block, flags=re.S)
            line = " | ".join("".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", c)) for c in cells)
        else:
            line = "".join(re.findall(r"<w:t(?: [^>]*)?>([^<]*)</w:t>", block))
        line = (line.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                .replace("&quot;", '"').replace("&apos;", "'"))
        if line.strip():
            out.append(line)
    # paragraphs inside table cells are matched twice (as w:p and inside w:tr); keep the first occurrence order
    seen, dedup = set(), []
    for ln in out:
        if ln in seen and " | " not in ln:
            continue
        seen.add(ln)
        dedup.append(ln)
    return "\n".join(dedup)


def zip_listing(path: str | Path, max_items: int = 200) -> str:
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
    lines = [f"ZIP archive, {len(infos)} members (open in the sandbox with zipfile.ZipFile(path); do not extract "
             f"outside the working folder):"]
    for i in infos[:max_items]:
        lines.append(f"  {i.filename}  ({i.file_size} bytes)")
    if len(infos) > max_items:
        lines.append(f"  ... ({len(infos) - max_items} more)")
    return "\n".join(lines)




@lru_cache(maxsize=64)
def _load_tables_cached(path: str) -> dict:
    return read_tables(path)
