#!/usr/bin/env python
"""One page for the demo: the review dossiers and the button that makes them.

    python launcher.py                     # opens http://127.0.0.1:8770 in the browser
    python launcher.py --collection PATH --key-file PATH --port 8770 --no-browser

The page is the offline viewer (reviewer/viewer.py) showing the latest run in outputs/, with a "New review" button
that runs run_review.py on the papers and the engine picked there. While a run goes on, the same page fills in:
each paper's four stages advance live, and each dossier joins the charts and the tabs the moment it is written.
Earlier runs open in place. The page is in Spanish or English (switch at the top); a run started on the Spanish page
writes its dossiers in Spanish (run_review.py --lang es).

Only this computer can reach it: the server listens on 127.0.0.1, refuses other host names, and takes actions only
with a token made at start-up. The launcher itself sends nothing anywhere; the review is run_review.py, unchanged,
with the options picked on the page. An API key comes from the environment (ANTHROPIC_API_KEY, GEMINI_API_KEY) or is
read from --key-file when a run starts; it goes to that run's process only and is never shown, logged or written.
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from reviewer.viewer import build_data, render_page

ROOT = Path(__file__).resolve().parent
OUTPUTS = ROOT / "outputs"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODES = ("anthropic", "openai", "gemini", "local", "check")
KEY_VARS = {"anthropic": ("ANTHROPIC_API_KEY",), "openai": ("OPENAI_API_KEY",), "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
RUN_NAME = re.compile(r"^[\w.-]+$")
DATA_LINE = re.compile(r"^(?:const|let) D = (.*);$", re.M)  # the data line of a viewer page (reviewer/viewer.py)
OPTS: argparse.Namespace


SUPPLEMENT_DIR = re.compile(r"^(suppl|supp_|si$|s\d|data|code|scripts?|figures?|figs?|tables?|appendi|extended|source|"
                            r"additional|online|materials?|repro|outputs?|results?|notebooks?|analysis|src|docs?)", re.I)


def list_papers(collection: Path) -> list[str]:
    """Same rule as reviewer.ingest.discover_papers, without importing the review stack."""
    try:
        entries = list(collection.iterdir())
    except OSError:
        return []
    subdirs = sorted(p.name for p in entries if p.is_dir() and not p.name.startswith((".", "__")))
    if any(p.is_file() and p.suffix.lower() == ".pdf" for p in entries):
        if not any(p.is_file() and p.name.lower() == "paper.pdf" for p in entries):
            try:  # a collection with a loose PDF at its top (ingest.is_collection_with_loose_pdf)
                own = [d for d in entries if d.is_dir() and d.name in subdirs and not SUPPLEMENT_DIR.match(d.name)
                       and any(f.is_file() and f.suffix.lower() == ".pdf" for f in d.iterdir())]
            except OSError:
                own = []
            if len(own) >= 2:
                return subdirs
        return [collection.name]
    if not subdirs and any(p.is_file() and not p.name.startswith(".") for p in entries):
        return [collection.name]
    return subdirs


def read_key_file() -> str:
    if not OPTS.key_file:
        return ""
    try:
        return re.sub(r"\s+", "", Path(OPTS.key_file).read_text(encoding="utf-8-sig"))
    except OSError:
        return ""


SESSION_KEY = {"anthropic": "", "openai": "", "gemini": ""}  # keys pasted in the page: in this process's memory only, never written or shown
UPLOADS = Path(__file__).resolve().parent / "uploads"
STAMP = re.compile(r"^\d{8}-\d{6}$")


def key_status() -> dict:
    out = {}
    for mode, names in KEY_VARS.items():
        if any(os.environ.get(n) for n in names):
            out[mode] = "env"
        elif mode == "anthropic" and read_key_file():
            out[mode] = "file"
        elif SESSION_KEY.get(mode):
            out[mode] = "session"
        else:
            out[mode] = ""
    return out


def ollama_models() -> list[str] | None:
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1.5) as r:
            names = [m["name"] for m in json.load(r).get("models", [])]
    except Exception:
        return None
    # a model built with a 32k context is the one the pipeline needs (see README); list it first
    return sorted(names, key=lambda n: ("32k" not in n, n))


def previous_runs(limit: int = 8) -> list[dict]:
    runs = []
    if not OUTPUTS.is_dir():
        return runs
    for d in OUTPUTS.iterdir():
        if d.name.startswith((".", "_")) or not RUN_NAME.match(d.name) or not (d / "index.html").is_file():
            continue
        info = {"name": d.name, "time": (d / "index.html").stat().st_mtime}
        try:
            rep = json.loads((d / "run_report.json").read_text(encoding="utf-8"))
            run = rep.get("run", {})
            info.update(papers=run.get("papers"), seconds=run.get("seconds"), cost=run.get("cost_usd"),
                        model=run.get("model"), lang=run.get("lang"), _coll=(rep.get("settings") or {}).get("collection"))
        except (OSError, ValueError, AttributeError):
            pass
        runs.append(info)
    return sorted(runs, key=lambda r: -r["time"])[:limit]


def same_folder(a, b) -> bool:
    """Whether two collection paths (absolute, or relative to the project as run_review.py was run) are one folder."""
    try:
        pa, pb = Path(a), Path(b)
        return (pa if pa.is_absolute() else ROOT / pa).resolve() == (pb if pb.is_absolute() else ROOT / pb).resolve()
    except (OSError, TypeError, ValueError):
        return False


def ordered_runs(collection: Path) -> list[dict]:
    """Finished runs, newest first, those of the given collection before the others."""
    runs = previous_runs(limit=60)
    mine = [r for r in runs if r.get("_coll") and same_folder(r["_coll"], collection)]
    return mine + [r for r in runs if r not in mine]


def empty_data(collection: Path) -> dict:
    return {"dossiers": [], "collection": {}, "run": {}, "evidence": {}, "files": {}, "pages": {},
            "collection_name": collection.name}


def _rebase(data: dict, name: str) -> dict:
    """Page images are relative to their run folder; the page lives at /, so point them at /runs/<name>/."""
    for p in (data.get("pages") or {}).values():
        if isinstance(p, dict) and p.get("img") and not str(p["img"]).startswith("/"):
            p["img"] = f"/runs/{quote(name)}/{p['img']}"
    return data


def run_data(name: str) -> dict | None:
    """What the page shows for a run: built from its folder while it is running (into live_assets/, so the run's own
    viewer build never writes the same image), read back from its finished viewer page once it is done."""
    if not RUN_NAME.match(name or "") or name.startswith((".", "_")):
        return None
    d = OUTPUTS / name
    if not d.is_dir():
        return None
    with JOB.cond:
        live = JOB.status == "running" and JOB.out is not None and JOB.out.name == name
        coll = Path(JOB.collection)
    if live:
        for attempt in range(3):  # a dossier.json caught half-written reads as bad JSON: try again a moment later
            try:
                return _rebase(build_data(d, coll, assets_name="live_assets"), name)
            except ValueError:
                time.sleep(0.4)
        return None
    f = d / "index.html"
    if f.is_file():
        m = DATA_LINE.search(f.read_text(encoding="utf-8", errors="replace"))
        if m:
            try:
                return _rebase(json.loads(m.group(1)), name)
            except ValueError:
                pass
    return None


class Job:
    """The one review run this launcher drives (one at a time)."""

    def __init__(self):
        self.cond = threading.Condition()
        self.gen = 0
        self.lines: list[str] = []
        self.status = "idle"
        self.proc = None
        self.out: Path | None = None
        self.started = self.ended = None
        self.rc = None
        self.mode = ""
        self.papers: list[str] = []
        self.model = ""
        self.lang = "en"
        self.collection = ""

    def snapshot(self) -> dict:
        return {"gen": self.gen, "status": self.status, "mode": self.mode, "papers": self.papers, "model": self.model,
                "lang": self.lang, "collection": self.collection, "out": self.out.name if self.out else None,
                "has_viewer": bool(self.out and (self.out / "index.html").is_file()),
                "started": self.started, "ended": self.ended, "rc": self.rc, "n": len(self.lines), "now": time.time()}

    def start(self, collection: Path, mode: str, papers: list[str], model: str, lang: str) -> None:
        all_papers = list_papers(collection)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = OUTPUTS / f"demo_{stamp}"
        cmd = [sys.executable, "-u", str(ROOT / "run_review.py"), "--collection", str(collection), "--out", str(out)]
        if papers and sorted(papers) != sorted(all_papers):
            cmd += ["--papers", *papers]
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        hidden = []
        if mode == "check":
            cmd.append("--check")
        else:
            cmd += ["--provider", mode, "--lang", lang]
            if mode == "local" and model:
                cmd += ["--model", model]
            if mode in KEY_VARS and not any(env.get(n) for n in KEY_VARS[mode]):
                key = (read_key_file() if mode == "anthropic" else "") or SESSION_KEY[mode]
                if key:
                    env[KEY_VARS[mode][0]] = key
        for names in KEY_VARS.values():
            hidden += [env[n] for n in names if env.get(n)]
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1, **kw)
        with self.cond:
            self.gen += 1
            self.lines, self.status, self.proc, self.out = [], "running", proc, out
            self.started, self.ended, self.rc = time.time(), None, None
            self.mode, self.papers, self.model = mode, papers or all_papers, model if mode == "local" else ""
            self.lang = lang if mode != "check" else ""
            self.collection = str(collection)
            self.cond.notify_all()
        threading.Thread(target=self._pump, args=(proc, hidden), daemon=True).start()

    def _pump(self, proc, hidden: list[str]) -> None:
        for raw in proc.stdout:
            line = raw.rstrip("\r\n")
            for h in hidden:
                line = line.replace(h, "***")
            with self.cond:
                self.lines.append(line)
                self.cond.notify_all()
        rc = proc.wait()
        with self.cond:
            if self.proc is proc:
                self.rc, self.ended = rc, time.time()
                if self.status != "stopped":
                    # --check exits 1 when it found problems: that is a finished check, not a crash
                    checked = self.mode == "check" and any(" Checked " in ln for ln in self.lines[-3:])
                    self.status = "done" if rc == 0 or checked else "failed"
                if self.mode == "check" and self.out and self.out.is_dir() and not any(self.out.iterdir()):
                    self.out.rmdir()  # --check writes nothing
                self.cond.notify_all()

    def stop(self) -> None:
        with self.cond:
            proc = self.proc
            if not proc or self.status != "running":
                return
            self.status = "stopped"
        if os.name == "nt":  # the run starts python sandboxes of its own: end the whole tree
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass


JOB = Job()


def initial_view() -> tuple[dict, str]:
    """What the page opens on: the running review, else the latest finished run of this collection in which every
    paper was reviewed (else its latest run, else another collection's), else an empty page. Every run stays in the
    run list."""
    with JOB.cond:
        running = JOB.status == "running" and JOB.out is not None
        name, coll = (JOB.out.name if running else ""), Path(JOB.collection or OPTS.collection or ".")
    if running:
        try:
            return run_data(name) or empty_data(coll), name
        except Exception:
            return empty_data(coll), name
    coll = Path(OPTS.collection or ".")
    runs = ordered_runs(coll)
    mine = [r for r in runs if r.get("_coll") and same_folder(r["_coll"], coll)]
    partial = None
    for group in (mine, [r for r in runs if r not in mine]):
        for r in group:
            try:
                data = run_data(r["name"])
            except Exception:
                data = None
            if data is None:
                continue
            if not any(isinstance(d, dict) and d.get("error") for d in data.get("dossiers") or []):
                return data, r["name"]
            partial = partial or (data, r["name"])
        if partial:
            return partial
    return empty_data(coll), ""


class Handler(BaseHTTPRequestHandler):
    server_version = "launcher"

    def log_message(self, fmt, *a):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        u = urlparse(self.path)
        if u.path == "/":
            data, name = initial_view()
            page = render_page(data)
            app = APP_JS.replace("__TOKEN__", self.server.token).replace("__RUN__", json.dumps(name))
            page = page.replace("</head>", f"<style>{APP_CSS}</style>\n</head>", 1)
            i = page.rindex("</body>")
            page = page[:i] + f"<script>{app}</script>\n" + page[i:]
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8",
                              {"Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                          "script-src 'unsafe-inline'; img-src 'self' data:; "
                                                          "frame-ancestors 'none'"})
        if u.path == "/api/state":
            coll = Path(OPTS.collection)
            with JOB.cond:
                job = JOB.snapshot()
            runs = [{k: v for k, v in r.items() if not k.startswith("_")} for r in ordered_runs(coll)[:10]]
            return self._json({"collection": str(coll), "papers": list_papers(coll), "keys": key_status(),
                               "ollama": ollama_models(), "runs": runs, "job": job})
        if u.path == "/api/papers":
            coll = Path(parse_qs(u.query).get("c", [""])[0]).expanduser()
            return self._json({"ok": coll.is_dir(), "papers": list_papers(coll) if coll.is_dir() else []})
        if u.path == "/api/data":
            try:
                data = run_data(parse_qs(u.query).get("run", [""])[0])
            except Exception as e:  # say what broke; the page keeps what it shows
                return self._json({"error": type(e).__name__}, 500)
            return self._json(data) if data is not None else self._json({"error": "run"}, 404)
        if u.path == "/api/events":
            return self._events()
        if u.path.startswith("/runs/"):
            return self._static(unquote(u.path[len("/runs/"):]))
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != self.server.token:
            return self._send(403, b"forbidden", "text/plain")
        if self.path.startswith("/api/upload?"):
            return self._upload()
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        if self.path == "/api/stop":
            JOB.stop()
            return self._json({"ok": True})
        if self.path == "/api/key":
            key = str(body.get("key") or "").strip()
            prov = body.get("provider") if body.get("provider") in SESSION_KEY else "anthropic"
            if not key:
                SESSION_KEY[prov] = ""
                return self._json({"ok": True, "keys": key_status()})
            if (len(key) > 400 or len(key) < 20 or any(c.isspace() for c in key)
                    or (prov in ("anthropic", "openai") and not key.startswith("sk-"))):
                return self._json({"error": "key"}, 400)
            SESSION_KEY[prov] = key
            return self._json({"ok": True, "keys": key_status()})
        if self.path != "/api/run":
            return self._json({"error": "not found"}, 404)
        mode = body.get("mode")
        lang = body.get("lang") if body.get("lang") in ("en", "es") else "en"
        coll = Path(str(body.get("collection") or "")).expanduser()
        if mode not in MODES:
            return self._json({"error": "mode"}, 400)
        if not coll.is_dir():
            return self._json({"error": "collection"}, 400)
        allp = list_papers(coll)
        wanted = set(body.get("papers") or [])
        papers = [p for p in allp if p in wanted]  # in collection order, whatever order they were ticked in
        if not papers:
            return self._json({"error": "papers"}, 400)
        if mode in KEY_VARS and not key_status()[mode]:
            return self._json({"error": "key"}, 400)
        with JOB.cond:  # checked and started under one lock: two quick clicks never start two runs
            if JOB.status == "running":
                return self._json({"error": "busy"}, 409)
            OPTS.collection = str(coll)
            JOB.start(coll, mode, papers, str(body.get("model") or ""), lang)
            return self._json({"ok": True, "job": JOB.snapshot()})

    def _upload(self):
        """One file of a folder dropped on the page, copied to uploads/<stamp>/<its path in the folder>."""
        q = parse_qs(urlparse(self.path).query)
        stamp, rel = q.get("d", [""])[0], q.get("p", [""])[0].replace("\\", "/")
        parts = rel.split("/")
        if not STAMP.match(stamp) or not rel or any(x in ("", ".", "..") or ":" in x for x in parts):
            return self._json({"error": "path"}, 400)
        n = int(self.headers.get("Content-Length") or 0)
        if n > 512 * 1024 * 1024:
            return self._json({"error": "size"}, 413)
        root = (UPLOADS / stamp).resolve()
        dest = root.joinpath(*parts).resolve()
        if root not in dest.parents:
            return self._json({"error": "path"}, 400)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            left = n
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 20))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        return self._json({"ok": True, "root": str(root)})

    def _events(self):
        """Server-sent events: every log line of the current run (from the start, or after Last-Event-ID), then
        an 'end' event with the final state. A reloaded page replays the whole run."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            pos = int(self.headers.get("Last-Event-ID", "-1")) + 1
        except ValueError:
            pos = 0
        with JOB.cond:
            gen = JOB.gen
        try:
            while True:
                with JOB.cond:
                    if JOB.gen == gen and len(JOB.lines) <= pos and JOB.status == "running":
                        JOB.cond.wait(timeout=15)
                    if JOB.gen != gen:
                        return
                    new = JOB.lines[pos:]
                    finished = JOB.status != "running"
                    snap = JOB.snapshot()
                chunk = "".join(f"id: {pos + i}\ndata: {json.dumps(t, ensure_ascii=False)}\n\n" for i, t in enumerate(new))
                pos += len(new)
                if finished and pos >= snap["n"]:
                    chunk += f"event: end\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
                elif not new:
                    chunk += ": ping\n\n"
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
                if finished and pos >= snap["n"]:
                    return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def _static(self, rel: str):
        base = OUTPUTS.resolve()
        try:
            p = (base / rel).resolve()
        except (OSError, ValueError):
            return self._send(404, b"not found", "text/plain")
        if base not in p.parents or not p.is_file():
            return self._send(404, b"not found", "text/plain")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json",):
            ctype += "; charset=utf-8"
        self._send(200, p.read_bytes(), ctype)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # on Windows SO_REUSEADDR lets a second server bind a port already in use: a port taken must fail, so the next is tried
    allow_reuse_address = os.name != "nt"


def main():
    global OPTS
    # the competition papers, unzipped inside the project folder (as the README says) or next to it
    default_coll = next((d for d in (ROOT / "AI_Robotix_Hackathon_Papers", ROOT.parent / "AI_Robotix_Hackathon_Papers")
                         if d.is_dir()), ROOT / "AI_Robotix_Hackathon_Papers")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection", default=str(default_coll) if default_coll.is_dir() else "",
                    help="collection folder shown on the page (it can be changed there)")
    ap.add_argument("--key-file", help="file holding the Anthropic API key, read when a run starts (never stored)")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true", help="do not open the page in the browser")
    OPTS = ap.parse_args()
    httpd = None
    for port in range(OPTS.port, OPTS.port + 20):
        try:
            httpd = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit(f"No free port from {OPTS.port} to {OPTS.port + 19}")
    httpd.token = secrets.token_urlsafe(24)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Launcher: {url}  (Ctrl+C to quit)", flush=True)
    if not OPTS.no_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOB.stop()
        httpd.server_close()


# ---- what the launcher adds to the viewer page: a "new review" sheet, and a live mode in which the collection view
# shows the running review (its progress in the chart's column, its figures ticking, each dossier joining as it lands)
APP_CSS = r"""
#lx-scrim{position:fixed;inset:0;z-index:40;background:rgba(0,0,0,.55);backdrop-filter:blur(3px);-webkit-backdrop-filter:blur(3px);
  opacity:0;pointer-events:none;transition:opacity .4s var(--ease)}
#lx-scrim.on{opacity:1;pointer-events:auto}
#lx-sheet{position:fixed;top:12px;right:12px;bottom:12px;z-index:41;width:min(560px,calc(100vw - 24px));background:var(--surf);border-radius:28px;
  box-shadow:0 40px 90px -30px rgba(0,0,0,.9),0 0 0 1px var(--line2);display:flex;flex-direction:column;overflow:hidden;
  transform:translateX(calc(100% + 30px));visibility:hidden;transition:transform .55s var(--ease),visibility 0s linear .55s}
#lx-sheet.on{transform:none;visibility:visible;transition:transform .55s var(--ease)}
.lx-head{display:flex;gap:14px;align-items:flex-start;padding:26px 28px 8px}
.lx-head > div{flex:1}
.lx-head h2{margin:0;font:500 31px/1.15 var(--display);letter-spacing:-.005em;color:var(--ink)}
.lx-head p{margin:6px 0 0;color:var(--muted);font-size:14px;max-width:46ch}
.lx-x{width:40px;height:40px;flex:none;border:0;border-radius:50%;background:var(--surf2);cursor:pointer;font-size:20px;line-height:1;color:var(--ink2);
  transition:background .2s,transform .3s var(--ease)}
.lx-x:hover{background:var(--surf3);transform:rotate(90deg)}
.lx-body{flex:1;overflow:auto;padding:4px 28px 24px}
.lx-sec{margin-top:22px}
.lx-cap{display:flex;justify-content:space-between;gap:10px;align-items:baseline;font:600 12px var(--sans);letter-spacing:.07em;text-transform:uppercase;
  color:var(--muted);margin-bottom:10px}
.lx-cap span + span{letter-spacing:0;text-transform:none;font-weight:500}
.lx-row{display:flex;gap:8px}
.lx-row input{flex:1;min-width:0;border:1px solid var(--line2);background:var(--surf2);border-radius:14px;padding:10px 14px;font:12.5px var(--mono);
  color:var(--ink);outline:none;transition:border-color .2s,box-shadow .2s}
.lx-row input:focus{border-color:var(--blue);box-shadow:0 0 0 3px var(--blue-bg)}
.lx-btn{border:0;background:var(--surf2);border-radius:999px;padding:9px 16px;cursor:pointer;font-weight:500;white-space:nowrap;transition:background .2s}
.lx-btn:hover{background:var(--surf3)}
.lx-msg{color:var(--red);font-size:13.5px;margin-top:8px}
.lx-chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.lx-chip{border:1px solid var(--line);background:var(--surf);border-radius:14px;padding:8px 13px 8px 10px;cursor:pointer;text-align:left;display:flex;gap:10px;
  align-items:center;transition:background .25s,border-color .25s,transform .18s var(--ease)}
.lx-chip:hover{transform:translateY(-1px)}
.lx-chip i{width:16px;height:16px;border-radius:5px;border:1.5px solid var(--line2);flex:none;background:var(--surf) no-repeat center/10px;
  transition:background-color .2s,border-color .2s}
.lx-chip.on{background:var(--blue-bg);border-color:var(--blue-line)}
.lx-chip.on i{background-color:var(--blue);border-color:var(--blue);
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'%3E%3Cpath d='M1.5 5.2 4 7.6 8.6 2.6' fill='none' stroke='%23111218' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")}
.lx-chip b{display:block;font-weight:600;font-size:14px} .lx-chip small{display:block;color:var(--muted);font-size:12px}
.lx-selinfo{margin-top:10px;font-size:13.5px;color:var(--muted);display:flex;gap:14px;align-items:center}
.lx-selinfo button{border:0;background:none;color:var(--blue);cursor:pointer;padding:0;font-weight:500}
.lx-modes{display:grid;gap:8px}
.lx-mode{border:1px solid var(--line);background:var(--surf);border-radius:18px;padding:12px 16px;cursor:pointer;text-align:left;display:grid;
  grid-template-columns:20px 1fr;gap:2px 12px;transition:border-color .25s,box-shadow .25s}
.lx-mode .dot{grid-row:span 2;width:20px;height:20px;border-radius:50%;border:1.5px solid var(--line2);margin-top:1px;transition:border .2s}
.lx-mode.on{border-color:var(--ink);box-shadow:var(--shc)}
.lx-mode.on .dot{border:6px solid var(--ink)}
.lx-mode b{font-weight:600} .lx-mode span{font-size:13px;color:var(--muted)}
.lx-mode .st{grid-column:2;font-size:12.5px;font-weight:600;margin-top:4px}
.lx-mode .st.ok{color:var(--blue)} .lx-mode .st.no{color:var(--red)}
.lx-mode.off{opacity:.5}
.lx-note{margin-top:12px;font-size:13px;color:var(--ink2);background:var(--surf2);border-radius:14px;padding:10px 14px}
.lx-runs{display:grid;gap:6px}
.lx-ritem{border:0;background:var(--surf2);border-radius:16px;padding:11px 14px;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 12px;
  align-items:center;text-align:left;cursor:pointer;transition:background .2s}
.lx-ritem:hover:not(:disabled){background:var(--surf3)}
.lx-ritem:disabled{opacity:.5;cursor:default}
.lx-ritem b{font:600 13px var(--mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.lx-ritem small{grid-column:1;color:var(--muted);font-size:12.5px}
.lx-ritem em{grid-row:1 / span 2;grid-column:2;font-style:normal;font-size:12.5px;font-weight:600;color:var(--blue);background:var(--blue-bg);
  border-radius:999px;padding:4px 11px}
.lx-ritem.on em{background:var(--ink);color:var(--on)}
.lx-foot{padding:16px 28px 22px;border-top:1px solid var(--line);display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.lx-est{flex:1 1 200px;font-size:13.5px;color:var(--muted)} .lx-est b{color:var(--ink);font-variant-numeric:tabular-nums}
.lx-run{height:52px;border:0;border-radius:999px;padding:0 26px 0 22px;background:linear-gradient(135deg,var(--lilac),var(--blue));color:var(--on);font:600 16px var(--sans);display:flex;gap:10px;
  align-items:center;cursor:pointer;box-shadow:0 16px 30px -16px rgba(169,184,255,.6);transition:transform .2s var(--ease),opacity .2s}
.lx-run:hover:not(:disabled){transform:translateY(-2px)} .lx-run:disabled{opacity:.35;cursor:default}
.lx-run svg{width:14px;height:14px}
.bar #lx-new{height:36px;padding:0 15px}
@media (max-width:720px){.bar #lx-new span:last-child{display:none}.bar #lx-new{width:36px;padding:0;justify-content:center}}
#lx-new .pulse{width:8px;height:8px;border-radius:50%;background:var(--blue);animation:lxpulse 1.6s infinite}
@keyframes lxpulse{0%{box-shadow:0 0 0 0 rgba(169,184,255,.55)}70%,100%{box-shadow:0 0 0 9px rgba(169,184,255,0)}}
.lx-prog{container-type:inline-size}
.lx-stop{border:0;background:var(--red-bg);color:var(--red);border-radius:999px;padding:8px 16px;font-weight:600;cursor:pointer}
.lx-overall{height:6px;border-radius:3px;background:var(--grey-bg);margin:16px 0 4px;overflow:hidden}
.lx-overall i{display:block;height:100%;width:0;background:var(--blue);border-radius:3px;transition:width .8s var(--ease)}
.lx-prog.fail .lx-overall i{background:var(--red)}
.lx-prow{display:grid;grid-template-columns:minmax(0,1fr) minmax(200px,52%);gap:6px 16px;align-items:center;padding:11px 0;border-top:1px solid var(--line)}
.lx-overall + .lx-prow{border-top:0}
@container (max-width:460px){.lx-prow{grid-template-columns:1fr}}
.lx-prow .nm{font-weight:600;font-size:14.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lx-prow .dt{font-size:12.5px;color:var(--muted);margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;transition:color .3s}
.lx-prow.fin .dt{color:var(--ink2)} .lx-prow.err .dt{color:var(--red)}
.lx-track{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:4px}
.lx-seg{height:26px;border-radius:999px;background:var(--grey-bg);position:relative;overflow:hidden;display:grid;place-items:center;font:600 10.5px var(--sans);color:var(--muted)}
.lx-seg span{position:relative;z-index:1;transition:color .35s;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%;padding:0 5px}
.lx-seg::before{content:"";position:absolute;inset:0;background:var(--blue);transform:scaleX(0);transform-origin:left;transition:transform .7s var(--ease)}
.lx-seg.on::before{background:linear-gradient(90deg,var(--blue),var(--lilac) 50%,var(--blue)) 0 0/200% 100%;transform:scaleX(1);animation:lxflow 1.6s linear infinite}
.lx-seg.ok::before{transform:scaleX(1)}
.lx-seg.bad::before{background:var(--red);transform:scaleX(1)}
.lx-seg.on span,.lx-seg.ok span,.lx-seg.bad span{color:var(--on)}
@keyframes lxflow{to{background-position:-200% 0}}
.lx-done{margin-top:14px;border-radius:18px;padding:14px 16px;display:flex;gap:14px;align-items:center;flex-wrap:wrap;background:var(--blue-bg)}
.lx-done.fail{background:var(--red-bg)}
.lx-done .t{flex:1 1 220px;font-weight:600}
.lx-done .t small{display:block;font-weight:400;color:var(--ink2);font-size:13px;overflow-wrap:anywhere}
.lx-log summary{cursor:pointer;color:var(--muted);font-size:14px}
.lx-log pre{max-height:340px;overflow:auto;background:#060608;border:1px solid var(--line);color:#d9d6e3;border-radius:16px;padding:14px 16px;font:12px/1.5 var(--mono);margin:12px 0 0;
  white-space:pre-wrap;overflow-wrap:anywhere}
.lx-cta p{color:var(--muted);margin:8px 0 18px}
.lx-who{display:flex;flex-direction:column;align-items:center;text-align:center;gap:2px}
#lx-toast{position:fixed;left:50%;bottom:26px;z-index:45;transform:translate(-50%,30px);opacity:0;background:var(--ink);color:var(--on);border-radius:999px;
  padding:12px 22px;font-size:14px;box-shadow:var(--sh3);transition:transform .5s var(--ease),opacity .4s;pointer-events:none;max-width:calc(100vw - 32px)}
#lx-toast.on{transform:translate(-50%,0);opacity:1}
/* the papers: a folder dropped here is copied to uploads/ on this computer */
.lx-drop{position:relative;display:grid;justify-items:center;text-align:center;gap:6px;padding:28px 20px 24px;border-radius:22px;cursor:pointer;
  border:1.5px dashed var(--line2);background:radial-gradient(120% 140% at 50% 0,rgba(169,184,255,.07),transparent 70%),var(--surf2);
  transition:border-color .25s,background-color .25s,transform .25s var(--ease)}
.lx-drop:hover,.lx-drop:focus-visible{border-color:var(--blue-line);outline:none}
.lx-drop.over{border-color:var(--blue);background-color:var(--blue-bg);transform:scale(1.01)}
.lx-drop .ic{width:46px;height:46px;border-radius:15px;display:grid;place-items:center;background:linear-gradient(135deg,var(--lilac),var(--blue));color:var(--on);margin-bottom:6px;
  box-shadow:0 12px 22px -12px rgba(169,184,255,.7)}
.lx-drop .ic svg{width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.lx-drop b{font:500 19px/1.25 var(--display);color:var(--ink)}
.lx-drop small{color:var(--muted);font-size:13px;max-width:40ch;line-height:1.45}
.lx-drop .pb{width:min(260px,80%);height:4px;border-radius:2px;background:var(--surf3);overflow:hidden;margin-top:8px;opacity:0;transition:opacity .3s}
.lx-drop .pb i{display:block;height:100%;width:100%;background:linear-gradient(90deg,var(--lilac),var(--blue));transform:scaleX(0);transform-origin:left;transition:transform .3s var(--ease)}
.lx-drop.busy .pb{opacity:1}
.lx-drop.done .ic{background:var(--mint)}
.lx-src{margin-top:10px;font:12px var(--mono);color:var(--faint);overflow-wrap:anywhere}
.lx-pickpdf{margin-top:8px;text-align:center}
.lx-link{border:0;background:none;color:var(--blue,#9db4ff);font:600 13px var(--sans,system-ui);cursor:pointer;padding:4px 6px}
.lx-link:hover{text-decoration:underline}
.lx-adv{margin-top:10px}
.lx-adv summary{cursor:pointer;color:var(--muted);font-size:13px;list-style:none}
.lx-adv summary::before{content:"+ "}
.lx-adv[open] summary::before{content:"− "}
.lx-adv .lx-row{margin-top:10px}
.lx-key{grid-column:2;display:flex;gap:8px;margin-top:10px}
.lx-key input{flex:1;min-width:0;border:1px solid var(--line2);background:var(--bg);border-radius:12px;padding:9px 12px;font:12.5px var(--mono);color:var(--ink);outline:none}
.lx-key input:focus{border-color:var(--blue)}
.lx-mode small{grid-column:2;color:var(--faint);font-size:12px;margin-top:6px;line-height:1.4}
@media (prefers-reduced-motion:reduce){.lx-drop{transition:none}}
@media (prefers-reduced-motion:reduce){#lx-sheet,#lx-scrim,#lx-toast,.lx-seg::before,.lx-overall i{transition:none !important;animation:none !important}}
"""

APP_JS = r"""
"use strict";
(() => {
const TOKEN = "__TOKEN__";
let SHOWN = __RUN__;    // the run on screen ("" when none)
const L = {
  es: {
    newBtn: "Subir artículos", liveBtn: "Revisión en curso",
    newT: "Nueva revisión", newS: "Elige los artículos y el motor. Cada artículo aparece en esta página en cuanto termina.",
    closeA: "Cerrar", coll: "Colección", load: "Cargar", all: "Todos", none: "Ninguno", engine: "Motor",
    sel: (a, b) => `${a} de ${b} artículos`, papers: n => `${n} artículo${n === 1 ? "" : "s"}`,
    nocoll: "No se encontró la carpeta o no tiene artículos.",
    m_anthropic: ["Claude Haiku 5.5", "API de Anthropic · el modo recomendado: 8/8 errores sembrados"],
    m_openai: ["GPT-6 Luna", "API de OpenAI · 8/8 errores sembrados"],
    m_gemini: ["Gemini 3.5 Flash", "API de Google · 8/8 errores sembrados"],
    m_local: ["Modelo local (Ollama)", "Gratis y sin internet; mucho más lento y menos preciso"],
    m_check: ["Solo comprobación", "Gratis, sin IA: lee cada PDF y archivo de datos y corre los chequeos numéricos"],
    keyenv: "✓ clave detectada", keyfile: "✓ clave leída del archivo al ejecutar",
    nokey: "Falta la clave: elige este motor y pégala", keysess: "✓ clave de esta sesión",
    s1: "1 · Artículos", s2: "2 · Motor", dropT: "Arrastra aquí un PDF o la carpeta de artículos",
    dropS: "o haz clic para elegir la carpeta · una subcarpeta por artículo, con su PDF, suplementos, datos y código",
    pickPdf: "o elige uno o varios PDF", dropUp: (k, n) => `Copiando ${k} de ${n} archivo${n === 1 ? "" : "s"}…`,
    dropOk: n => `Listo: ${n} archivo${n === 1 ? "" : "s"} copiado${n === 1 ? "" : "s"} a uploads/ en este equipo`,
    dropErr: "No se pudo copiar la carpeta.", adv: "Usar una carpeta que ya está en este equipo",
    keyPh_anthropic: "Pega tu clave de Anthropic (sk-ant-…)", keyPh_openai: "Pega tu clave de OpenAI (sk-…)",
    keyPh_gemini: "Pega tu clave de Google Gemini", keyUse: "Usar", keyBad: "Esa clave no parece válida.",
    keyNote: "Queda solo en la memoria de este programa mientras está abierto: no se guarda en disco ni se muestra.",
    introNew: "Subir mis artículos",
    noollama: "Ollama no responde en este equipo",
    langNote: "Los dossiers se escribirán en español. Para escribirlos en inglés, cambia el idioma arriba (ES / EN).",
    run: "Ejecutar revisión",
    est_anthropic: (n, c) => `Estimado: <b>≈ $${c}</b> y unos <b>3 min</b> · los ${n} artículos se revisan en paralelo`,
    est_openai: n => `Estimado: <b>≈ $${(n * 0.03).toFixed(2)}</b> y unos <b>3 min</b> · los ${n} artículos se revisan en paralelo`,
    est_gemini: n => `Estimado: <b>≈ $${(n * 0.30).toFixed(2)}</b> y unos <b>3 min</b> · los ${n} artículos se revisan en paralelo`,
    est_local: n => `<b>Gratis</b> · varios minutos por artículo, uno a la vez`,
    est_check: n => `<b>Gratis</b> · menos de un minuto · no genera dossiers`,
    prev: "Resultados anteriores", ropen: "Abrir", shown: "En pantalla",
    rinfo: (p, s, c, l, m) => [p != null ? `${p} artículo${p === 1 ? "" : "s"}` : "", m ? String(m).replace(/^\w+:/, "") : "", s != null ? fmtDur(s) : "",
                               c != null ? `$${Number(c).toFixed(3)}` : "", l === "es" ? "español" : l === "en" ? "inglés" : ""].filter(Boolean).join(" · "),
    busy: "Ya hay una revisión en curso.", errkey: "Falta la clave de la API.", errp: "Elige al menos un artículo.", errdata: "No se pudieron leer esos resultados.",
    progT: "Progreso de la revisión", stop: "Detener", log: "Ver el registro completo",
    s_run: "Cada artículo pasa por lectura, análisis, verificación y dossier.", s_check: "Lectura de PDFs y datos + chequeos numéricos, sin modelo.",
    stages: ["Lectura", "Análisis", "Verificación", "Dossier"], cstages: ["Resumen", "Visor"], chk: ["Lectura"],
    coll_row: "Toda la colección", coll_sub: "Resumen comparado y visor interactivo",
    wait: "En espera", reading: "Leyendo PDFs, tablas y código…",
    analysing: "Extrayendo afirmaciones, buscando errores y reproduciendo en Python…",
    step: (n, p) => `Paso ${n} en Python: ${p}`,
    hunt: n => `Búsqueda de errores: ${n} problema${n == 1 ? "" : "s"} con cita verificada · segundo revisor…`,
    verified: (k, n) => `El segundo revisor confirmó ${k} de ${n} problemas · escribiendo el dossier…`,
    pdone: (s, c, k) => `Listo en ${s} s · $${c} · ${k} citas verificadas`,
    reused: "Dossier reutilizado de una ejecución anterior",
    perr: "Error: se escribió un dossier de respaldo",
    chkdone: (a, b, f) => `${a} · ${b} · ${f} alertas numéricas`, pages: n => `${n} páginas`,
    csum: "Escribiendo el resumen de la colección…", cdone: n => `Visor listo · ${n} citas enlazadas`,
    d_chk: (n, p) => [`Comprobación completa`, `${n} artículo${n === 1 ? "" : "s"} leído${n === 1 ? "" : "s"} · ${p === "OK" ? "sin problemas" : p.replace("problem(s)", "problema(s)")} · el detalle está en el registro`],
    d_fail: ["La ejecución terminó con un error", "Abre el registro completo para ver el motivo."],
    d_stop: ["Ejecución detenida", "Los dossiers ya escritos siguen en pantalla."],
    closeLive: "Cerrar",
    kLive: c => `En vivo · ${c}`, tRun: n => `Revisando ${n} artículo${n === 1 ? "" : "s"}`, tCheck: n => `Comprobando ${n} artículo${n === 1 ? "" : "s"}`,
    tDone: (k, n) => `${k} de ${n} listo${n === 1 ? "" : "s"}`,
    ledeRun: (m, l) => `Motor: ${m} · dossiers en ${l === "es" ? "español" : "inglés"}. Cada artículo se suma a las gráficas en cuanto termina, con cada cita enlazada a su fuente.`,
    ledeCheck: "Sin modelo: se lee cada PDF y archivo de datos y se corren los chequeos numéricos.",
    dec_running: "En curso", dec_done: "Lista", dec_failed: "Error", dec_stopped: "Detenida",
    decsub: (k, n) => `${k} de ${n} artículo${n === 1 ? "" : "s"} listo${n === 1 ? "" : "s"}`,
    decdef_running: "La recomendación de cada artículo aparece al terminar su dossier.", decdef_done: "", decdef_failed: "", decdef_stopped: "",
    rsWait: "Aparece al terminar cada artículo", rsNoAI: "Solo en revisiones con IA", rsRunning: "En curso", rsEnded: "Duración total", rsCost: "Estimado hasta ahora", rsFree: "Sin costo",
    emptyLive: "Los bloques aparecen aquí en cuanto termina el primer artículo.",
    whoSub: (n, m) => `${n} artículo${n === 1 ? "" : "s"} · ${m}`,
    idleK: "Revisor trazable", idleT: "Revisa una colección", idleSoft: "con un clic",
    idleLede: "Elige los artículos y el motor: cada artículo aparece aquí en cuanto termina, con cada afirmación comprobada y cada cita enlazada a su fuente.",
    idleDec: "Aún no hay revisiones en esta carpeta.", emptyIdle: "Aún no hay resultados. Pulsa «Subir artículos».",
    ctaT: "Empieza una revisión", ctaS: "Elige los artículos y el motor; la página se llena sola mientras trabaja.",
    toast: (s, c, n) => `Revisión terminada · ${n} dossier${n === 1 ? "" : "s"} · ${s}${c ? " · " + c : ""}`,
  },
  en: {
    newBtn: "Upload papers", liveBtn: "Review running",
    newT: "New review", newS: "Pick the papers and the engine. Each paper appears on this page the moment it is done.",
    closeA: "Close", coll: "Collection", load: "Load", all: "All", none: "None", engine: "Engine",
    sel: (a, b) => `${a} of ${b} papers`, papers: n => `${n} paper${n === 1 ? "" : "s"}`,
    nocoll: "Folder not found, or it holds no papers.",
    m_anthropic: ["Claude Haiku 5.5", "Anthropic API · recommended: 8/8 planted errors"],
    m_openai: ["GPT-6 Luna", "OpenAI API · 8/8 planted errors"],
    m_gemini: ["Gemini 3.5 Flash", "Google API · 8/8 planted errors"],
    m_local: ["Local model (Ollama)", "Free and offline; much slower and less accurate"],
    m_check: ["Check only", "Free, no AI: reads every PDF and data file and runs the numeric checks"],
    keyenv: "✓ key found", keyfile: "✓ key read from the file at run time",
    nokey: "No key yet: pick this engine and paste it", keysess: "✓ key for this session",
    s1: "1 · Papers", s2: "2 · Engine", dropT: "Drop a PDF or the folder of papers here",
    dropS: "or click to choose the folder · one sub-folder per paper, with its PDF, supplements, data and code",
    pickPdf: "or choose one or more PDFs", dropUp: (k, n) => `Copying ${k} of ${n} file${n === 1 ? "" : "s"}…`,
    dropOk: n => `Done: ${n} file${n === 1 ? "" : "s"} copied to uploads/ on this computer`,
    dropErr: "The folder could not be copied.", adv: "Use a folder already on this computer",
    keyPh_anthropic: "Paste your Anthropic key (sk-ant-…)", keyPh_openai: "Paste your OpenAI key (sk-…)",
    keyPh_gemini: "Paste your Google Gemini key", keyUse: "Use", keyBad: "That does not look like a valid key.",
    keyNote: "Kept only in this program's memory while it runs: never written to disk or shown.",
    introNew: "Upload my papers",
    noollama: "Ollama is not answering on this computer",
    langNote: "The dossiers will be written in English. To write them in Spanish, switch the language at the top (ES / EN).",
    run: "Run the review",
    est_anthropic: (n, c) => `Estimate: <b>≈ $${c}</b> and about <b>3 min</b> · the ${n} papers are reviewed in parallel`,
    est_openai: n => `Estimate: <b>≈ $${(n * 0.03).toFixed(2)}</b> and about <b>3 min</b> · the ${n} papers are reviewed in parallel`,
    est_gemini: n => `Estimate: <b>≈ $${(n * 0.30).toFixed(2)}</b> and about <b>3 min</b> · the ${n} papers are reviewed in parallel`,
    est_local: n => `<b>Free</b> · several minutes per paper, one at a time`,
    est_check: n => `<b>Free</b> · under a minute · writes no dossiers`,
    prev: "Earlier results", ropen: "Open", shown: "On screen",
    rinfo: (p, s, c, l, m) => [p != null ? `${p} paper${p === 1 ? "" : "s"}` : "", m ? String(m).replace(/^\w+:/, "") : "", s != null ? fmtDur(s) : "",
                               c != null ? `$${Number(c).toFixed(3)}` : "", l === "es" ? "Spanish" : l === "en" ? "English" : ""].filter(Boolean).join(" · "),
    busy: "A review is already running.", errkey: "The API key is missing.", errp: "Pick at least one paper.", errdata: "Those results could not be read.",
    progT: "Review progress", stop: "Stop", log: "Show the full log",
    s_run: "Each paper goes through reading, analysis, verification and dossier.", s_check: "Reading PDFs and data + numeric checks, no model.",
    stages: ["Read", "Analyse", "Verify", "Dossier"], cstages: ["Summary", "Viewer"], chk: ["Read"],
    coll_row: "Whole collection", coll_sub: "Cross-paper summary and interactive viewer",
    wait: "Waiting", reading: "Reading PDFs, tables and code…",
    analysing: "Extracting claims, hunting errors and reproducing in Python…",
    step: (n, p) => `Python step ${n}: ${p}`,
    hunt: n => `Error hunt: ${n} problem${n == 1 ? "" : "s"} with a verified citation · second referee…`,
    verified: (k, n) => `The second referee confirmed ${k} of ${n} problems · writing the dossier…`,
    pdone: (s, c, k) => `Done in ${s} s · $${c} · ${k} verified citations`,
    reused: "Dossier reused from an earlier run",
    perr: "Error: a fallback dossier was written",
    chkdone: (a, b, f) => `${a} · ${b} · ${f} numeric flags`, pages: n => `${n} pages`,
    csum: "Writing the collection summary…", cdone: n => `Viewer ready · ${n} citations linked`,
    d_chk: (n, p) => [`Check complete`, `${n} paper${n === 1 ? "" : "s"} read · ${p === "OK" ? "no problems" : p} · details in the log`],
    d_fail: ["The run ended with an error", "Open the full log to see why."],
    d_stop: ["Run stopped", "The dossiers already written stay on screen."],
    closeLive: "Close",
    kLive: c => `Live · ${c}`, tRun: n => `Reviewing ${n} paper${n === 1 ? "" : "s"}`, tCheck: n => `Checking ${n} paper${n === 1 ? "" : "s"}`,
    tDone: (k, n) => `${k} of ${n} done`,
    ledeRun: (m, l) => `Engine: ${m} · dossiers in ${l === "es" ? "Spanish" : "English"}. Each paper joins the charts the moment it is done, every quote linked to its source.`,
    ledeCheck: "No model: every PDF and data file is read and the numeric checks are run.",
    dec_running: "Running", dec_done: "Done", dec_failed: "Error", dec_stopped: "Stopped",
    decsub: (k, n) => `${k} of ${n} paper${n === 1 ? "" : "s"} done`,
    decdef_running: "Each paper's recommendation appears when its dossier is written.", decdef_done: "", decdef_failed: "", decdef_stopped: "",
    rsWait: "Appears as each paper finishes", rsNoAI: "Only in reviews with AI", rsRunning: "Running", rsEnded: "Total time", rsCost: "Estimated so far", rsFree: "No cost",
    emptyLive: "The blocks appear here as soon as the first paper is done.",
    whoSub: (n, m) => `${n} paper${n === 1 ? "" : "s"} · ${m}`,
    idleK: "Traceable reviewer", idleT: "Review a collection", idleSoft: "in one click",
    idleLede: "Pick the papers and the engine: each paper appears here the moment it is done, every claim checked and every quote linked to its source.",
    idleDec: "No reviews in this folder yet.", emptyIdle: "No results yet. Press “Upload papers”.",
    ctaT: "Start a review", ctaS: "Pick the papers and the engine; the page fills itself in while it works.",
    toast: (s, c, n) => `Review finished · ${n} dossier${n === 1 ? "" : "s"} · ${s}${c ? " · " + c : ""}`,
  }
};
const lt = (k, ...a) => { const v = (L[LANG] || L.es)[k]; return typeof v === "function" ? v(...a) : v; };
function fmtDur(s){ s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return m ? `${m} min ${String(s % 60).padStart(2, "0")} s` : `${s} s`; }
const pretty = id => String(id).replace(/^\d+[_\s-]*/, "").replace(/_/g, " ");
const base = p => String(p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop();
const POST = (url, body) => fetch(url, {method: "POST", headers: {"Content-Type": "application/json", "X-Token": TOKEN}, body: JSON.stringify(body || {})});
const PLAY = '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.5v11l9.5-5.5z" fill="currentColor"/></svg>';
const UPLOAD = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V4M7.5 8.5 12 4l4.5 4.5M5 15v3.5A1.5 1.5 0 0 0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const PLUS = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';

let S = null, sel = new Set(), mode = "check", es = null, R = null, clock = null, pendingData = 0;

// ---- the page's own parts: the hero button, the sheet, the log card, the toast
const newBtn = document.createElement("button");
newBtn.className = "pbtn dark sm"; newBtn.id = "lx-new"; newBtn.dataset.lx = "new";
$("#tools").prepend(newBtn);  // in the top bar: always in sight, wherever the page is scrolled
document.body.insertAdjacentHTML("beforeend", `<div id="lx-scrim" data-lx="hide"></div><section id="lx-sheet" role="dialog" aria-modal="true" aria-labelledby="lx-title"></section><div id="lx-toast" role="status"></div>`);
const sheet = $("#lx-sheet");
const logEl = document.createElement("section");
logEl.className = "sec";
logEl.innerHTML = `<details class="lx-log"><summary></summary><pre></pre></details>`;
const logPre = logEl.querySelector("pre");

const busy = () => !!(R && !R.final);
const sheetOpen = () => sheet.classList.contains("on");
function paintNewBtn(){
  newBtn.classList.toggle("dark", !busy());
  newBtn.innerHTML = busy() ? `<span class="pulse"></span><span>${esc(lt("liveBtn"))}</span>` : `${UPLOAD}<span>${esc(lt("newBtn"))}</span>`;
}
// the run card below the comb gets its own "New review" button; the page was drawn before this script, so it is redrawn once
window.INTRO_ACT = () => busy() ? "" : `<button class="igo ghost" data-lx="new">${UPLOAD}<span>${esc(lt("introNew"))}</span></button>`;
if (window.paintIntro) window.paintIntro();
window.JOURNEY_ACT = () => busy() ? "" : `<button class="pbtn dark sm" data-lx="new">${UPLOAD}${esc(lt("newBtn"))}</button>`;
if (CURRENT === "summary" && !LIVE) fillAll([[$("#sideB"), journey(), 0]]);
function openSheet(){ renderSheet(); sheet.classList.add("on"); $("#lx-scrim").classList.add("on"); setTimeout(() => { const b = $("#lx-run"); if (b && !b.disabled) b.focus(); }, 350); }
function hideSheet(){ sheet.classList.remove("on"); $("#lx-scrim").classList.remove("on"); }
let toastT = 0;
function toast(msg){ const el = $("#lx-toast"); el.textContent = msg; el.classList.add("on"); clearTimeout(toastT); toastT = setTimeout(() => el.classList.remove("on"), 6000); }
function redraw(){ fillSum(); const v = CURRENT || "summary"; CURRENT = null; show(v); }

// ---- the sheet: collection, papers, engine, earlier runs
function available(m){
  if (!S) return false;
  if (m === "anthropic" || m === "openai" || m === "gemini") return !!S.keys[m];
  if (m === "local") return !!(S.ollama && S.ollama.length);
  return true;
}
function renderSheet(){
  if (!S) return;
  const ms = ["anthropic", "openai", "gemini", "check"];  // any of the three providers, with the key you have
  if (S.ollama && S.ollama.length) ms.splice(3, 0, "local");
  const modes = ms.map(m => {
    const [name, desc] = lt("m_" + m);
    let st = "";
    if (m in S.keys) st = S.keys[m] ? `<div class="st ok">${esc(lt(S.keys[m] === "file" ? "keyfile" : S.keys[m] === "session" ? "keysess" : "keyenv"))}</div>` : `<div class="st no">${esc(lt("nokey"))}</div>`;
    if (m === "local") st = S.ollama && S.ollama.length ? `<div class="st ok">✓ ${esc(S.ollama[0])}</div>` : `<div class="st no">${esc(lt("noollama"))}</div>`;
    const key = m in S.keys && m === mode && S.keys[m] !== "env" && S.keys[m] !== "file"
      ? `<div class="lx-key"><input type="password" id="lx-key" placeholder="${esc(lt("keyPh_" + m))}" autocomplete="off" spellcheck="false"><button class="lx-btn" data-lx="key">${esc(lt("keyUse"))}</button></div><small>${esc(lt("keyNote"))}</small>` : "";
    return `<div class="lx-mode${m === mode ? " on" : ""}${available(m) ? "" : " off"}" data-lx="mode" data-m="${m}" role="button" tabindex="0"><span class="dot"></span><b>${esc(name)}</b><span>${esc(desc)}</span>${st}${key}</div>`;
  }).join("");
  const chips = S.papers.map(p => `<button class="lx-chip${sel.has(p) ? " on" : ""}" data-lx="chip" data-p="${esc(p)}"><i></i><span><b>${esc(pretty(p))}</b><small>${esc(p.match(/^\d+/)?.[0] || "")}</small></span></button>`).join("");
  const runs = (S.runs || []).map(r => `<button class="lx-ritem${r.name === SHOWN ? " on" : ""}" data-lx="open" data-run="${esc(r.name)}"${busy() ? " disabled" : ""}>` +
    `<b>${esc(r.name)}</b><small>${esc(lt("rinfo", r.papers, r.seconds, r.cost, r.lang, r.model))}</small><em>${esc(lt(r.name === SHOWN ? "shown" : "ropen"))}</em></button>`).join("");
  sheet.innerHTML = `<div class="lx-head"><div><h2 id="lx-title">${esc(lt("newT"))}</h2><p>${esc(lt("newS"))}</p></div><button class="lx-x" data-lx="hide" aria-label="${esc(lt("closeA"))}">×</button></div>` +
    `<div class="lx-body">` +
    `<div class="lx-sec"><div class="lx-cap"><span>${esc(lt("s1"))}</span><span>${esc(lt("papers", S.papers.length))}</span></div>` +
      `<div class="lx-drop${DROP.cls}" id="lx-drop" data-lx="pick" role="button" tabindex="0"><input type="file" id="lx-file" webkitdirectory multiple hidden>` +
        `<div class="ic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 7.5A1.5 1.5 0 0 1 4.5 6H9l2 2h8.5A1.5 1.5 0 0 1 21 9.5v8A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/><path d="M12 11v5M9.5 13.5 12 11l2.5 2.5"/></svg></div>` +
        `<b>${esc(DROP.title || lt("dropT"))}</b><small id="lx-dropsub">${esc(DROP.sub || lt("dropS"))}</small><div class="pb"><i id="lx-pb"></i></div></div>` +
      `<div class="lx-pickpdf"><input type="file" id="lx-pdf" accept=".pdf,application/pdf" multiple hidden><button class="lx-link" data-lx="pickpdf">${esc(lt("pickPdf"))}</button></div>` +
      `<div class="lx-src">${esc(S.collection)}</div>` +
      `<details class="lx-adv"><summary>${esc(lt("adv"))}</summary><div class="lx-row"><input type="text" id="lx-coll" value="${esc(S.collection)}" spellcheck="false" autocomplete="off"><button class="lx-btn" data-lx="load">${esc(lt("load"))}</button></div></details>` +
      (S.papers.length ? "" : `<div class="lx-msg">${esc(lt("nocoll"))}</div>`) +
      `<div class="lx-chips">${chips}</div>` +
      `<div class="lx-selinfo"><span id="lx-selinfo">${esc(lt("sel", sel.size, S.papers.length))}</span><button data-lx="all">${esc(lt("all"))}</button><button data-lx="none">${esc(lt("none"))}</button></div></div>` +
    `<div class="lx-sec"><div class="lx-cap"><span>${esc(lt("s2"))}</span></div><div class="lx-modes">${modes}</div>` +
      (mode === "check" ? "" : `<div class="lx-note">${esc(lt("langNote"))}</div>`) + `</div>` +
    (runs ? `<div class="lx-sec"><details class="lx-adv"${PREV_OPEN ? " open" : ""}><summary>${esc(lt("prev"))} · ${(S.runs || []).length}</summary><div class="lx-runs" style="margin-top:10px">${runs}</div></details></div>` : "") +
    `</div><div class="lx-foot"><div class="lx-est" id="lx-est"></div><button class="lx-run" id="lx-run" data-lx="run">${PLAY}<span>${esc(lt("run"))}</span></button></div>`;
  const inp = $("#lx-coll");
  inp.addEventListener("input", () => { S.collection = inp.value; });
  inp.addEventListener("keydown", e => { if (e.key === "Enter") reloadColl(); });
  const kin = $("#lx-key");
  if (kin) kin.addEventListener("keydown", e => { if (e.key === "Enter") useKey(); });
  const drop = $("#lx-drop"), file = $("#lx-file");
  file.addEventListener("change", () => upload([...file.files].map(f => [f.webkitRelativePath || f.name, f])));
  const pdfs = $("#lx-pdf");
  pdfs.addEventListener("change", () => upload([...pdfs.files].map(f => [f.name, f])));
  drop.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " "){ e.preventDefault(); file.click(); } });
  drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", async e => { e.preventDefault(); drop.classList.remove("over"); upload(await dropped(e.dataTransfer)); });
  renderEst();
}
// ---- a dropped or chosen folder is copied, file by file, to uploads/<stamp>/ and becomes the collection
const DROP = {cls: "", title: "", sub: ""};
let PREV_OPEN = false;
document.addEventListener("toggle", e => { if (e.target.closest && e.target.closest("#lx-sheet .lx-runs") === null && e.target.querySelector && e.target.querySelector(".lx-runs")) PREV_OPEN = e.target.open; }, true);
async function dropped(dt){
  const out = [];
  async function walk(en, path){
    if (en.isFile) out.push([path + en.name, await new Promise((ok, no) => en.file(ok, no))]);
    else if (en.isDirectory){ const r = en.createReader(); let b;
      do { b = await new Promise((ok, no) => r.readEntries(ok, no)); for (const x of b) await walk(x, path + en.name + "/"); } while (b.length); }
  }
  for (const en of [...dt.items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean)) await walk(en, "");
  return out;
}
async function upload(list){
  if (busy() || DROP.cls === " busy") return;
  list = list.filter(([p]) => !p.split("/").some(x => x.startsWith(".") || x === "__MACOSX" || x === "Thumbs.db"));
  if (!list.length) return;
  if (list.some(([p]) => !p.includes("/"))){
    const slug = n => n.replace(/\.pdf$/i, "").replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 60) || "paper";
    const loosePdf = list.filter(([p]) => !p.includes("/") && /\.pdf$/i.test(p)), first = loosePdf.length ? slug(loosePdf[0][0]) : "paper";
    list = list.map(([p, f]) => p.includes("/") ? [p, f] : /\.pdf$/i.test(p) ? [slug(p) + "/" + p, f] : [first + "/" + p, f]);
  }
  const d = new Date(), z = n => String(n).padStart(2, "0");
  const stamp = `${d.getFullYear()}${z(d.getMonth() + 1)}${z(d.getDate())}-${z(d.getHours())}${z(d.getMinutes())}${z(d.getSeconds())}`;
  const total = list.reduce((a, [, f]) => a + f.size, 0) || 1;
  let sent = 0, root = "";
  const paint = (k) => { const pb = $("#lx-pb"), sub = $("#lx-dropsub"); DROP.sub = lt("dropUp", k, list.length);
    if (pb) pb.style.transform = `scaleX(${sent / total})`; if (sub) sub.textContent = DROP.sub; };
  DROP.cls = " busy"; const el = $("#lx-drop"); if (el) el.classList.add("busy");
  try {
    for (let k = 0; k < list.length; k++){
      paint(k + 1);
      const [rel, f] = list[k];
      const r = await fetch(`/api/upload?d=${stamp}&p=${encodeURIComponent(rel)}`, {method: "POST", headers: {"X-Token": TOKEN}, body: f});
      if (!r.ok) throw new Error("upload");
      root = (await r.json()).root; sent += f.size;
    }
    paint(list.length);
    const tops = new Set(list.map(([p]) => p.split("/")[0])), nested = list.every(([p]) => p.includes("/"));
    const coll = tops.size === 1 && nested ? root + "/" + [...tops][0] : root;  // a folder of paper folders, or the papers themselves
    Object.assign(DROP, {cls: " done", title: [...tops].join(" · ").slice(0, 80), sub: lt("dropOk", list.length)});
    await reloadColl(coll);
  } catch (e) {
    Object.assign(DROP, {cls: "", title: "", sub: lt("dropErr")}); renderSheet();
  }
}
async function useKey(){
  const kin = $("#lx-key"); if (!kin) return;
  const r = await POST("/api/key", {key: kin.value.trim(), provider: mode}); kin.value = "";
  if (!r.ok){ toast(lt("keyBad")); return; }
  S.keys = (await r.json()).keys; renderSheet();
}
function renderEst(){
  const est = $("#lx-est"), run = $("#lx-run"); if (!est) return;
  const n = sel.size;
  est.innerHTML = busy() ? esc(lt("busy")) : n ? lt("est_" + mode, n, (n * 0.04).toFixed(2)) : esc(lt("errp"));
  run.disabled = busy() || !n || !available(mode);
}
async function reloadColl(path){
  const c = (path || $("#lx-coll").value || "").trim();
  const r = await (await fetch("/api/papers?c=" + encodeURIComponent(c))).json();
  S.collection = c; S.papers = r.papers; sel = new Set(r.papers); renderSheet();
}
async function loadState(){
  S = await (await fetch("/api/state")).json();
  return S;
}
async function fetchData(name){
  try { const r = await fetch("/api/data?run=" + encodeURIComponent(name)); return r.ok ? await r.json() : null; }
  catch (e) { return null; }
}
async function openRun(name){
  if (busy()) return;
  const d = await fetchData(name);
  if (!d){ const est = $("#lx-est"); if (est) est.textContent = lt("errdata"); return; }
  hideSheet(); R = null; LIVE = null; SHOWN = name; paintNewBtn();
  loadData(d);
}
async function start(){
  if (busy() || !sel.size) return;
  const body = {collection: S.collection, mode, papers: [...sel], model: mode === "local" && S.ollama ? S.ollama[0] : "", lang: LANG};
  const r = await POST("/api/run", body); const j = await r.json();
  if (!r.ok){ $("#lx-est").textContent = j.error === "busy" ? lt("busy") : j.error === "key" ? lt("errkey") : j.error === "papers" ? lt("errp") : lt("nocoll"); return; }
  hideSheet();
  attach(j.job, true);
}

// ---- live mode: the collection view shows the running review
function emptyFor(job){ return {dossiers: [], collection: {}, run: {}, evidence: {}, files: {}, pages: {}, collection_name: base(job.collection)}; }
function elapsed(){ if (!R) return 0; const end = R.final ? (R.final.ended || R.final.now) : Date.now() / 1000 - R.skew; return Math.max(0, (end || 0) - R.job.started); }
function engineName(){ return R.job.mode === "local" && R.model ? R.model : (lt("m_" + R.job.mode) || [R.job.mode])[0]; }
function liveModel(){
  const B = summaryModel(), n = R.rows.length, k = R.rows.filter(r => r.state).length, has = D.dossiers.length > 0;
  const st = R.final ? R.final.status : "running";
  return Object.assign({}, B, {
    kicker: esc(lt("kLive", D.collection_name || base(R.job.collection))),
    title: `${esc(R.check ? lt("tCheck", n) : lt("tRun", n))}<span class="soft">${esc(lt("tDone", k, n))}</span>`,
    lede: esc(R.check ? lt("ledeCheck") : lt("ledeRun", engineName(), R.job.lang)),
    alerts: "", decision: lt("dec_" + st), tone: st === "failed" || st === "stopped" ? "r" : "b",
    decsub: esc(lt("decsub", k, n)), decdef: esc(lt("decdef_" + st) || ""),
    ro: {q: has ? B.ro.q : null, p: has ? B.ro.p : null, s: [Math.round(elapsed())], c: R.check ? null : [R.cost]},
    ring: has ? B.ring : {},
    rs: {q: has ? B.rs.q : lt(R.check ? "rsNoAI" : "rsWait"), p: has ? B.rs.p : lt(R.check ? "rsNoAI" : "rsWait"), s: lt(st === "running" ? "rsRunning" : "rsEnded"), c: lt(R.check ? "rsFree" : "rsCost")},
    empty: has ? B.empty : lt("emptyLive")
  });
}
function liveLeft(){
  if (D.dossiers.length) return collLeft();
  return `<div class="hnote">${esc(lt("whoSub", R.rows.length, R.check ? lt("m_check")[0] : engineName()))}</div>` +
    `<div class="plist">${R.rows.map(r => `<div class="prow2" style="cursor:default"><span><b>${esc(pretty(r.id))}</b><small>${esc(r.id)}</small></span></div>`).join("")}</div>`;
}
const segNames = i => i === "c" ? lt("cstages") : R.check ? lt("chk") : lt("stages");
const detailOf = (r, i) => r.detail ? (typeof r.detail === "function" ? r.detail() : r.detail) : i === "c" ? lt("coll_sub") : lt("wait");
function segClass(r, k){ const bad = r.state === "err"; return k < r.st ? "ok" : k === r.st && bad ? "bad" : k === r.st && r.on ? "on" : ""; }
function rowHTML(i, r){
  const name = i === "c" ? lt("coll_row") : pretty(r.id);
  return `<div class="lx-prow${r.state === "done" || (i === "c" && r.st >= 2) ? " fin" : ""}${r.state === "err" ? " err" : ""}" id="lx-row-${i}">` +
    `<div><div class="nm" title="${esc(i === "c" ? "" : r.id)}">${esc(name)}</div><div class="dt">${esc(detailOf(r, i))}</div></div>` +
    `<div class="lx-track">${segNames(i).map((s, k) => `<div class="lx-seg ${segClass(r, k)}"><span>${esc(s)}</span></div>`).join("")}</div></div>`;
}
function barPct(){
  if (R.final && R.final.status === "done") return 100;
  const per = R.check ? 1 : 4, total = R.rows.length * per + (R.check ? 0 : 2);
  const units = R.rows.reduce((a, r) => a + Math.min(per, r.st + (r.on ? .5 : 0)), 0) + (R.check ? 0 : R.coll.st + (R.coll.on ? .5 : 0));
  return Math.min(98, 100 * units / Math.max(1, total));
}
function doneHTML(){
  const f = R.final; if (!f) return "";
  let txt, cls = "lx-done";
  if (f.status === "done") txt = lt("d_chk", R.rows.length, R.checked || "OK");
  else if (f.status === "stopped"){ txt = [lt("d_stop")[0], D.dossiers.length ? lt("d_stop")[1] : ""]; cls += " fail"; }
  else { const last = (logPre.textContent.trim().split("\n").filter(Boolean).pop() || "").replace(/^\d\d:\d\d:\d\d /, "");
         txt = [lt("d_fail")[0], last ? last.slice(0, 260) : lt("d_fail")[1]]; cls += " fail"; }
  return `<div class="${cls}"><div class="t">${esc(txt[0])}<small>${esc(txt[1])}</small></div><button class="pbtn" data-lx="close">${esc(lt("closeLive"))}</button></div>`;
}
function progressHTML(){
  return `<section class="cardx lx-prog${R.final && R.final.status !== "done" ? " fail" : ""}" id="lx-prog"><div class="ph"><div><h2>${esc(lt("progT"))}</h2>` +
    `<div class="sub">${esc(R.check ? lt("s_check") : lt("s_run"))}</div></div>${R.final ? "" : `<button class="lx-stop" data-lx="stop">${esc(lt("stop"))}</button>`}</div>` +
    `<div class="lx-overall"><i id="lx-bar" style="width:${barPct().toFixed(1)}%"></i></div>` +
    R.rows.map((r, i) => rowHTML(i, r)).join("") + (R.check ? "" : rowHTML("c", R.coll)) + `<div id="lx-donebox">${doneHTML()}</div></section>`;
}
function paintRow(i){
  const r = i === "c" ? R.coll : R.rows[i], el = document.getElementById("lx-row-" + i);
  if (el){
    el.querySelector(".dt").textContent = detailOf(r, i);
    el.classList.toggle("fin", r.state === "done" || (i === "c" && r.st >= 2));
    el.classList.toggle("err", r.state === "err");
    el.querySelectorAll(".lx-seg").forEach((s, k) => { s.className = "lx-seg " + segClass(r, k); });
  }
  const bar = $("#lx-bar"); if (bar) bar.style.width = barPct().toFixed(1) + "%";
}
function heroCount(){  // "k of n done" in the band follows each finished paper, without re-pouring the page
  if (!R || !LIVE || LIVE.center !== progressHTML || CURRENT !== "summary") return;
  const M = liveModel(); swapText($("#title"), M.title, 40); swapText($("#decsub"), M.decsub, 60);
}
function tick(){
  if (!R || !LIVE || CURRENT !== "summary") return;
  roll($("#ro-s"), [Math.round(elapsed())], dur);
}
function refreshData(){  // a dossier was written: pour the run's data into the page (once per burst of lines)
  if (pendingData) return;
  pendingData = setTimeout(async () => {
    pendingData = 0;
    if (!R || R.final) return;
    const name = R.job.out, d = await fetchData(name);
    if (d && R && LIVE && SHOWN === name) loadData(d, true);
  }, 400);
}
function attach(job, fresh){
  if (es) es.close();
  clearInterval(clock); clearTimeout(pendingData); pendingData = 0;
  const check = job.mode === "check";
  R = {job, check, rows: job.papers.map(id => ({id, st: 0, on: false, detail: null, state: ""})),
       coll: {st: 0, on: false, detail: null}, cost: 0, final: null, model: job.model || "", skew: Date.now() / 1000 - job.now, checked: null};
  logPre.textContent = "";
  logEl.querySelector("details").open = false;
  LIVE = {model: liveModel, el: logEl, left: liveLeft, center: progressHTML};
  const same = SHOWN === job.out;
  SHOWN = job.out;
  paintNewBtn(); renderEst();
  if (fresh || !same) loadData(emptyFor(job)); else redraw();
  if (CURRENT !== "summary") show("summary");
  scroller().scrollTo({top: 0, behavior: REDUCED ? "auto" : "smooth"});
  clock = setInterval(tick, 1000);
  es = new EventSource("/api/events");
  es.onmessage = e => onLine(JSON.parse(e.data));
  es.addEventListener("end", e => { es.close(); es = null; finish(JSON.parse(e.data)); });
}
function rowFor(name){
  let i = R.rows.findIndex(r => r.id === name);
  if (i < 0) i = R.rows.findIndex(r => r.id.startsWith(name) || name.startsWith(r.id));
  return i;
}
function onLine(line){
  if (!R) return;
  const atEnd = logPre.scrollTop + logPre.clientHeight >= logPre.scrollHeight - 8;
  logPre.append(line + "\n");
  if (atEnd) logPre.scrollTop = logPre.scrollHeight;
  const body = line.replace(/^\d\d:\d\d:\d\d /, "");
  let m, i;
  const set = (i, patch) => { const r = i === "c" ? R.coll : R.rows[i], was = r.state; Object.assign(r, patch); paintRow(i); if (r.state !== was) heroCount(); };
  if ((m = body.match(/^Reviewing \d+ paper\(s\) from .* with (\S+), \d+ in parallel/))){ R.model = m[1].replace(/^anthropic:|^openai:|^local:|^gemini:/, ""); }
  else if ((m = body.match(/^\[([^\]]+)\] ingesting/)) && (i = rowFor(m[1])) >= 0) set(i, {st: 0, on: true, detail: () => lt("reading")});
  else if ((m = body.match(/^\[([^\]]+)\] (extraction, error hunt|stage 1|stage 2)/)) && (i = rowFor(m[1])) >= 0){ if (R.rows[i].st < 1) set(i, {st: 1, on: true, detail: () => lt("analysing")}); }
  else if ((m = body.match(/^\s*\[([^\]]+)\] step (\d+): (.*?)\s*->\s*(ok|error)\s*$/)) && (i = rowFor(m[1])) >= 0){ const n = m[2], p = m[3]; if (R.rows[i].st <= 1) set(i, {st: 1, on: true, detail: () => lt("step", n, p)}); }
  else if ((m = body.match(/^\[([^\]]+)\] error hunt.*?\): (\d+) problem/)) && (i = rowFor(m[1])) >= 0){ const n = m[2]; set(i, {st: 2, on: true, detail: () => lt("hunt", n)}); }
  else if ((m = body.match(/^\[([^\]]+)\] verifier: (\d+)\/(\d+)/)) && (i = rowFor(m[1])) >= 0){ const k = m[2], n = m[3]; set(i, {st: 3, on: true, detail: () => lt("verified", k, n)}); }
  else if ((m = body.match(/^\[([^\]]+)\] done in ([\d.]+)s, \$([\d.]+), citations kept (\d+)/)) && (i = rowFor(m[1])) >= 0){
    const [s, c, k] = [m[2], m[3], m[4]], r = R.rows[i]; R.cost += +c;
    set(i, {st: 4, on: false, state: r.state === "err" ? "err" : "done", detail: r.state === "err" ? r.detail : () => lt("pdone", Math.round(+s), c, k)});
    if (CURRENT === "summary") roll($("#ro-c"), [R.cost], usd);
    refreshData();
  }
  else if ((m = body.match(/^\[([^\]]+)\] reused existing dossier/)) && (i = rowFor(m[1])) >= 0){ set(i, {st: 4, on: false, state: "done", detail: () => lt("reused")}); refreshData(); }
  else if ((m = body.match(/^\[([^\]]+)\] (ERROR|fatal)/)) && (i = rowFor(m[1])) >= 0){ set(i, {state: "err", detail: () => lt("perr")}); refreshData(); }
  else if ((m = body.match(/^\[([^\]]+)\] (EMPTY|CANNOT READ):? ?(.*)/)) && (i = rowFor(m[1])) >= 0){ const w = m[3]; set(i, {st: 0, on: false, state: "err", detail: m[2] + (w ? ": " + w : "")}); }
  else if ((m = body.match(/^\[([^\]]+)\] main=.*? \| (\d+) PDF\(s\), (\d+) pages, ([\d,]+) chars .*numeric-check flags (\d+)(.*)$/)) && (i = rowFor(m[1])) >= 0){
    const [np, pg, f, w] = [m[2], m[3], m[5], m[6]];
    set(i, {st: 1, on: false, state: /WARNING/.test(w) ? "err" : "done",
            detail: /WARNING/.test(w) ? "⚠ " + w.replace(/^\s*\|\s*WARNING:\s*/, "") : () => lt("chkdone", np + " PDF", lt("pages", pg), f)});
  }
  else if ((m = body.match(/^Checked \d+ paper folder\(s\) in [\d.]+ s: (.*)$/))){ R.checked = m[1]; }
  else if (/^Collection summary/.test(body)) set("c", {st: 0, on: true, detail: () => lt("csum")});
  else if ((m = body.match(/^Viewer: .*\((\d+) citations linked/))){ const n = m[1]; set("c", {st: 2, on: false, detail: () => lt("cdone", n)}); }
  else if ((m = body.match(/^Done: .*est\. \$([\d.]+)/))){ R.cost = +m[1]; }
}
async function finish(job){
  R.final = job; clearInterval(clock); clearTimeout(pendingData); pendingData = 0;
  if (job.status === "done" && R.check) R.rows.forEach(r => { if (!r.state){ r.state = "done"; r.st = 1; } });
  R.rows.forEach(r => { r.on = false; }); R.coll.on = false;
  if (job.status === "done" && !R.check) R.coll.st = 2;
  paintNewBtn();
  loadState().then(() => renderSheet());
  if (job.status === "done" && !R.check && job.has_viewer){
    const d = await fetchData(job.out);
    if (d && SHOWN === job.out){
      const n = d.dossiers.length, cost = ((d.run || {}).run || {}).cost_usd;
      LIVE = null; loadData(d);
      toast(lt("toast", fmtDur(elapsed()), cost != null ? "$" + Number(cost).toFixed(3) : "", n));
      return;
    }
  }
  if (job.status !== "done") logEl.querySelector("details").open = true;
  if (LIVE && LIVE.center === progressHTML) redraw();
}
function closeLive(){
  R = null; paintNewBtn();
  if (D.dossiers.length){ LIVE = null; redraw(); return; }
  const last = (S && S.runs || [])[0];
  if (last) openRun(last.name); else idle();
}

// ---- nothing to show yet: an invitation instead of an empty dashboard
function idle(){
  LIVE = {el: document.createElement("div"), left: () => "",
    model: () => Object.assign({}, summaryModel(), {kicker: esc(lt("idleK")), title: `${esc(lt("idleT"))}<span class="soft">${esc(lt("idleSoft"))}</span>`,
      lede: esc(lt("idleLede")), alerts: "", decision: "-", tone: "g", decsub: esc(lt("idleDec")), decdef: "",
      ro: {q: null, p: null, s: null, c: null}, ring: {}, rs: {q: "", p: "", s: "", c: ""}, empty: lt("emptyIdle")}),
    center: () => `<section class="cardx lx-cta"><div class="ph"><div><h2>${esc(lt("ctaT"))}</h2></div></div><p>${esc(lt("ctaS"))}</p>` +
      `<button class="pbtn dark" data-lx="new">${PLUS}${esc(lt("newBtn"))}</button></section>`};
  redraw();
}

// ---- events
document.addEventListener("click", ev => {
  const el = (ev.target.closest ? ev.target : document.body).closest("[data-lx]"); if (!el) return;
  const a = el.dataset.lx;
  if (a === "new"){ if (busy()){ show("summary"); scroller().scrollTo({top: 0, behavior: REDUCED ? "auto" : "smooth"}); } else openSheet(); }
  else if (a === "hide") hideSheet();
  else if (a === "run") start();
  else if (a === "stop") POST("/api/stop");
  else if (a === "close") closeLive();
  else if (a === "load") reloadColl();
  else if (a === "pick"){ if (!busy() && !ev.target.closest("input")) $("#lx-file").click(); }
  else if (a === "pickpdf"){ if (!busy()) $("#lx-pdf").click(); }
  else if (a === "key") useKey();
  else if (a === "open") openRun(el.dataset.run);
  else if (a === "all" || a === "none"){ if (busy()) return; sel = new Set(a === "all" ? S.papers : []); renderSheet(); }
  else if (a === "chip"){ if (busy()) return; const p = el.dataset.p; sel.has(p) ? sel.delete(p) : sel.add(p);
    el.classList.toggle("on", sel.has(p)); $("#lx-selinfo").textContent = lt("sel", sel.size, S.papers.length); renderEst(); }
  else if (a === "mode"){ if (busy() || ev.target.closest(".lx-key")) return; if (mode !== el.dataset.m){ mode = el.dataset.m; renderSheet(); } }
});
// while the sheet is open, the arrow keys stay in it (they would turn the papers behind it) and Escape closes it
window.addEventListener("keydown", e => {
  if (!sheetOpen()) return;
  if (e.key === "Escape"){ hideSheet(); e.stopImmediatePropagation(); }
  else if (e.key.startsWith("Arrow")) e.stopImmediatePropagation();
}, true);
LANG_HOOKS.push(() => { paintNewBtn(); renderSheet(); logEl.querySelector("summary").textContent = lt("log"); });

(async function boot(){
  logEl.querySelector("summary").textContent = lt("log");
  paintNewBtn();
  const empty = !D.dossiers.length && !SHOWN;
  if (empty) idle();  // before the first paint: no empty dashboard flashes by
  await loadState();
  sel = new Set(S.papers);
  // the first provider whose key is already set; else Claude, whose card asks for one
  mode = ["anthropic", "openai", "gemini"].find(m => S.keys[m]) || "anthropic";
  renderSheet();
  if (S.job && S.job.status === "running") attach(S.job, false);
  else if (empty) openSheet();
})();
})();
"""

if __name__ == "__main__":
    main()
