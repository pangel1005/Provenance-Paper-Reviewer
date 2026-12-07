"""Parse each Excel sheet once per run.

pandas reads .xlsx/.xlsm with openpyxl, which is pure Python: a 24 MB supplement takes about 2.6 s per sheet, and
the reproduction agent re-reads the same sheets in every script (Mathys 2019: about 15 s per step). `install()`
wraps pandas' openpyxl reader so that the converted cell values of a sheet are stored on disk the first time (by
ingest, or by the first script) and loaded in milliseconds afterwards.

The result is identical to an uncached read: the cache holds the per-row cell values exactly as pandas converts
them (`OpenpyxlReader._convert_cell`), and the rest of `get_sheet_data` (stop after `file_rows_needed` rows, trim
trailing empty cells and rows, pad to a rectangle) is applied to them as pandas does; header, skiprows, usecols,
dtype etc. are then handled by pandas itself. Only the default reader settings are cached (read_only, data_only);
any other workbook, any other pandas version, or any error falls back to pandas' own reader.

This module must not import the `reviewer` package: the sandbox imports it on its own (see sandbox.HEADER).
"""
from __future__ import annotations

import hashlib
import os
import pickle
import tempfile

TESTED_PANDAS = ("2.3.",)


def default_dir() -> str:
    return os.path.join(tempfile.gettempdir(), "paper-reviewer-xlsx-cache")


def _key(path: str, sheet_title: str) -> str:
    st = os.stat(path)
    raw = f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{sheet_title}"
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _rows(reader, sheet) -> list:
    """Every row of the sheet as pandas converts it, trailing empty cells trimmed (pandas' first loop)."""
    if reader.book.read_only:
        sheet.reset_dimensions()
    out = []
    for row in sheet.rows:
        r = [reader._convert_cell(cell) for cell in row]
        while r and r[-1] == "":
            r.pop()
        out.append(r)
    return out


def _finish(rows: list, file_rows_needed) -> list:
    """The rest of pandas' get_sheet_data, applied to cached rows."""
    data = [list(r) for r in (rows if file_rows_needed is None else rows[:file_rows_needed])]
    last = max((i for i, r in enumerate(data) if r), default=-1)
    data = data[: last + 1]
    if data:
        width = max(len(r) for r in data)
        if min(len(r) for r in data) < width:
            data = [r + (width - len(r)) * [""] for r in data]
    return data


def install(cache_dir: str | None = None) -> bool:
    """Wrap pandas' openpyxl sheet reader with the cache. Returns False (and changes nothing) when the installed
    pandas is not a tested version."""
    try:
        import pandas as pd
        from pandas.io.excel._openpyxl import OpenpyxlReader
    except Exception:
        return False
    if not pd.__version__.startswith(TESTED_PANDAS):
        return False
    if getattr(OpenpyxlReader.get_sheet_data, "_xlsx_cache", False):
        return True
    cache_dir = cache_dir or default_dir()
    original = OpenpyxlReader.get_sheet_data

    def get_sheet_data(self, sheet, file_rows_needed=None):
        try:
            path = getattr(getattr(getattr(self, "handles", None), "handle", None), "name", None)  # opened file
            path = path if isinstance(path, str) else None  # in-memory buffers are not cached
            if not path or not os.path.isfile(path) or not (self.book.read_only and getattr(self.book, "_data_only", True)):
                return original(self, sheet, file_rows_needed)
            f = os.path.join(cache_dir, _key(path, sheet.title) + ".pkl")
            if os.path.isfile(f):
                with open(f, "rb") as fh:
                    rows = pickle.load(fh)
            else:
                rows = _rows(self, sheet)
                os.makedirs(cache_dir, exist_ok=True)
                tmp = f"{f}.{os.getpid()}.tmp"
                with open(tmp, "wb") as fh:
                    pickle.dump(rows, fh, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp, f)  # atomic: parallel writers of the same sheet cannot leave a torn file
            return _finish(rows, file_rows_needed)
        except Exception:
            return original(self, sheet, file_rows_needed)

    get_sheet_data._xlsx_cache = True
    OpenpyxlReader.get_sheet_data = get_sheet_data
    return True
