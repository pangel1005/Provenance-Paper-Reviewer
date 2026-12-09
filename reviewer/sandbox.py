"""Runs the reproduction code the agent writes.

Each call is saved as ``repro/step_NN.py`` (exactly as executed, so line
numbers in citations are real) and its output as ``repro/step_NN.out.txt``.
Scripts run in a separate, isolated Python process (``-I``) with a timeout,
with the paper folder exposed read-only by convention through ``PAPER_DIR``.

Network use is refused: the competition requires that only the supplied
collection is used as evidence during judging.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from . import xlsx_cache

BANNED = re.compile(
    r"\b(import\s+(requests|urllib3?|httpx|socket|aiohttp|http\.client|ftplib|smtplib|webbrowser)|"
    r"from\s+(requests|urllib3?|httpx|socket|aiohttp|http)\b|urlopen|urlretrieve|pd\.read_\w+\(\s*['\"]https?://|"
    r"subprocess|os\.system|shutil\.rmtree|os\.remove|os\.unlink)", re.I)

SECRET_NAME = re.compile(r"(API_?KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)

HEADER = '''# Auto-generated reproduction step for paper {paper_id} (step {n}).
# Run from this folder with PAPER_DIR pointing at the paper folder:
#   PAPER_DIR=<collection>/{paper_id} python {name}
import os, sys, warnings
warnings.filterwarnings("ignore")
PAPER_DIR = os.environ["PAPER_DIR"]
if os.environ.get("XLSX_CACHE_DIR"):  # speed only: each Excel sheet is parsed once per run, same values (xlsx_cache.py)
    sys.path.append(os.environ["XLSX_CACHE_LIB"]); import xlsx_cache; xlsx_cache.install(os.environ["XLSX_CACHE_DIR"]); sys.path.pop()
# ---- agent code starts at the next line ----
'''


class Sandbox:
    def __init__(self, paper_dir: Path, repro_dir: Path, paper_id: str, timeout: int = 180, max_output: int = 12_000):
        self.paper_dir = paper_dir.resolve()
        self.repro_dir = repro_dir
        self.repro_dir.mkdir(parents=True, exist_ok=True)
        self.paper_id = paper_id
        self.timeout = timeout
        self.max_output = max_output
        self.n = 0

    def _relative(self, out: str) -> str:
        """Folders of this machine written as names (a traceback names the script's full path): the output is the
        same on every machine and in every run folder, so a recorded run replays exactly, and no local path is shown."""
        names = [(self.repro_dir.resolve(), "repro"), (self.paper_dir, "PAPER_DIR"),
                 (Path(sys.prefix).resolve(), "<python>"), (Path(sys.base_prefix).resolve(), "<python>")]
        for folder, name in sorted(names, key=lambda x: -len(str(x[0]))):
            for form in {str(folder), folder.as_posix()}:
                out = out.replace(form + "\\", name + "/").replace(form + "/", name + "/").replace(form, name)
        return out

    def run(self, code: str, purpose: str = "") -> dict:
        self.n += 1
        name = f"step_{self.n:02d}.py"
        header = HEADER.format(paper_id=self.paper_id, n=self.n, name=name)
        if purpose:
            header = f"# Purpose: {' '.join(purpose.split())[:300]}\n" + header  # one line: the rest would run as code
        full = header + code.rstrip() + "\n"
        path = self.repro_dir / name
        path.write_text(full, encoding="utf-8")
        offset = full.count("\n", 0, len(header))  # agent line k == file line k + offset

        if BANNED.search(code):
            out = ("REFUSED: network access, subprocesses and file deletion are not allowed in the sandbox. "
                   "Use only the files under PAPER_DIR.")
            (self.repro_dir / f"step_{self.n:02d}.out.txt").write_text(out, encoding="utf-8")
            return {"file": f"repro/{name}", "ok": False, "output": out, "line_offset": offset}

        # the script gets no credential of the machine it runs on: its output is saved and shown in the dossier
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith(("ANTHROPIC", "OPENAI", "GEMINI", "GOOGLE", "AWS_", "AZURE_", "GH_", "GITHUB_", "HF_", "KAGGLE_"))
               and not SECRET_NAME.search(k)}
        env.update(PAPER_DIR=str(self.paper_dir), PYTHONIOENCODING="utf-8", MPLBACKEND="Agg",
                   XLSX_CACHE_DIR=xlsx_cache.default_dir(), XLSX_CACHE_LIB=str(Path(__file__).resolve().parent),
                   HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9", NO_PROXY="")
        try:
            # -I ignores PYTHONIOENCODING, so UTF-8 is forced with -X: on Windows "β ≤ 0.05" would not print otherwise
            p = subprocess.run([sys.executable, "-I", "-X", "utf8", name], cwd=self.repro_dir, env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=self.timeout)
            out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr[-4000:]) if p.returncode != 0 and p.stderr else "")
            ok = p.returncode == 0
        except subprocess.TimeoutExpired:
            out, ok = f"TIMEOUT after {self.timeout}s", False
        out = self._relative(out)
        if len(out) > self.max_output:
            out = out[: self.max_output // 2] + f"\n...[{len(out) - self.max_output} chars truncated]...\n" + out[-self.max_output // 2:]
        (self.repro_dir / f"step_{self.n:02d}.out.txt").write_text(out, encoding="utf-8")
        return {"file": f"repro/{name}", "output_file": f"repro/step_{self.n:02d}.out.txt", "ok": ok,
                "output": out or "(no output - remember to print results)", "line_offset": offset}
