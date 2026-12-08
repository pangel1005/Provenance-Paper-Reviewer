#!/usr/bin/env python
"""One-click demo launcher: a local page with one button that runs run_review.py, shows each paper's progress live
and opens the offline viewer the moment the run ends.

    python launcher.py                     # opens http://127.0.0.1:8770 in the browser
    python launcher.py --collection PATH --key-file PATH --port 8770 --no-browser

The page is in Spanish or English (switch at the top). Only this computer can reach it: the server listens on
127.0.0.1 and refuses other host names. The launcher itself sends nothing anywhere; the review is run_review.py,
unchanged, with the options picked on the page. An API key comes from the environment (ANTHROPIC_API_KEY,
GEMINI_API_KEY) or is read from --key-file when a run starts; it goes to that run's process only and is never shown,
logged or written to disk.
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
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
OUTPUTS = ROOT / "outputs"
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
MODES = ("anthropic", "gemini", "local", "check")
KEY_VARS = {"anthropic": ("ANTHROPIC_API_KEY",), "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}
OPTS: argparse.Namespace


def list_papers(collection: Path) -> list[str]:
    """Same rule as reviewer.ingest.discover_papers, without importing the review stack."""
    try:
        entries = list(collection.iterdir())
    except OSError:
        return []
    subdirs = sorted(p.name for p in entries if p.is_dir() and not p.name.startswith((".", "__")))
    if any(p.is_file() and p.suffix.lower() == ".pdf" for p in entries):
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


def key_status() -> dict:
    out = {}
    for mode, names in KEY_VARS.items():
        if any(os.environ.get(n) for n in names):
            out[mode] = "env"
        elif mode == "anthropic" and read_key_file():
            out[mode] = "file"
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


def previous_runs(limit: int = 5) -> list[dict]:
    runs = []
    if not OUTPUTS.is_dir():
        return runs
    for d in OUTPUTS.iterdir():
        if d.name.startswith((".", "_")) or not (d / "index.html").is_file():
            continue
        info = {"name": d.name, "time": (d / "index.html").stat().st_mtime}
        try:
            run = json.loads((d / "run_report.json").read_text(encoding="utf-8")).get("run", {})
            info.update(papers=run.get("papers"), seconds=run.get("seconds"), cost=run.get("cost_usd"),
                        model=run.get("model"))
        except (OSError, ValueError):
            pass
        runs.append(info)
    return sorted(runs, key=lambda r: -r["time"])[:limit]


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
        self.collection = ""

    def snapshot(self) -> dict:
        viewer = None
        if self.out and self.status == "done" and (self.out / "index.html").is_file():
            viewer = f"/runs/{self.out.name}/index.html"
        return {"gen": self.gen, "status": self.status, "mode": self.mode, "papers": self.papers, "model": self.model,
                "collection": self.collection, "out": self.out.name if self.out else None, "viewer": viewer,
                "started": self.started, "ended": self.ended, "rc": self.rc, "n": len(self.lines), "now": time.time()}

    def start(self, collection: Path, mode: str, papers: list[str], model: str) -> None:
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
            cmd += ["--provider", mode]
            if mode == "local" and model:
                cmd += ["--model", model]
            if mode == "anthropic" and not env.get("ANTHROPIC_API_KEY"):
                key = read_key_file()
                if key:
                    env["ANTHROPIC_API_KEY"] = key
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
            page = PAGE.replace("__TOKEN__", self.server.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8",
                              {"Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                          "script-src 'unsafe-inline'; img-src 'self' data:; "
                                                          "frame-ancestors 'none'"})
        if u.path == "/api/state":
            coll = Path(OPTS.collection)
            with JOB.cond:
                job = JOB.snapshot()
            return self._json({"collection": str(coll), "papers": list_papers(coll), "keys": key_status(),
                               "ollama": ollama_models(), "runs": previous_runs(), "job": job})
        if u.path == "/api/papers":
            q = dict(x.split("=", 1) for x in u.query.split("&") if "=" in x)
            coll = Path(unquote(q.get("c", ""))).expanduser()
            return self._json({"ok": coll.is_dir(), "papers": list_papers(coll) if coll.is_dir() else []})
        if u.path == "/api/events":
            return self._events()
        if u.path.startswith("/runs/"):
            return self._static(unquote(u.path[len("/runs/"):]))
        self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-Token") != self.server.token:
            return self._send(403, b"forbidden", "text/plain")
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)
        if self.path == "/api/stop":
            JOB.stop()
            return self._json({"ok": True})
        if self.path != "/api/run":
            return self._json({"error": "not found"}, 404)
        mode = body.get("mode")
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
        with JOB.cond:
            if JOB.status == "running":
                return self._json({"error": "busy"}, 409)
        OPTS.collection = str(coll)
        JOB.start(coll, mode, papers, str(body.get("model") or ""))
        with JOB.cond:
            return self._json({"ok": True, "job": JOB.snapshot()})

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


def main():
    global OPTS
    default_coll = ROOT.parent / "AI_Robotix_Hackathon_Papers"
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
            httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if httpd is None:
        sys.exit(f"No free port from {OPTS.port} to {OPTS.port + 19}")
    httpd.daemon_threads = True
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


PAGE = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Revisor trazable · demo</title>
<style>
:root{
  --bg:#f4f1ea; --surf:#fffdf9; --surf2:#faf7f1; --line:#e6e0d4; --line2:#d5ccbc; --ink:#151515; --ink2:#38352f; --muted:#69645a;
  --blue:#2a55e5; --blue-bg:#ebf0ff; --blue-line:#c2d0fb; --red:#f0471a; --red-bg:#fff0e9; --red-line:#ffc4b0; --grey:#c8c0b1; --grey-bg:#efebe3;
  --sans:"Segoe UI Variable Text","SF Pro Text",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --display:"Segoe UI Variable Display","SF Pro Display",Inter,system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  --mono:ui-monospace,"Cascadia Mono","SFMono-Regular",Consolas,monospace;
  --ease:cubic-bezier(.22,.8,.24,1);
  --sh1:0 1px 2px rgba(60,45,20,.06);
  --sh2:0 1px 0 rgba(255,255,255,.9) inset,0 1px 2px rgba(60,45,20,.05),0 16px 36px -22px rgba(60,45,20,.32);
  color-scheme:light;
}
*{box-sizing:border-box;min-width:0}
html,body{margin:0}
body{font:15px/1.55 var(--sans);color:var(--ink);-webkit-font-smoothing:antialiased;min-height:100vh;
  background:radial-gradient(circle at 1px 1px,rgba(90,70,40,.09) 1px,transparent 1.4px) 0 0/18px 18px,var(--bg)}
button,input{font:inherit;color:inherit}
[hidden]{display:none !important}
header{height:60px;display:flex;align-items:center;gap:14px;padding:0 22px;background:rgba(255,253,249,.92);border-bottom:1px solid var(--line);
  position:sticky;top:0;z-index:5;box-shadow:0 10px 28px -22px rgba(60,45,20,.45)}
.mark{display:grid;grid-template-columns:repeat(3,6px);gap:2px}
.mark i{width:6px;height:6px;border-radius:1.5px;background:var(--ink)} .mark i.o{background:var(--red)} .mark i.e{background:transparent}
header b{font:600 16px var(--display);letter-spacing:-.01em}
header .s{color:var(--muted);font-size:14px;border-left:1px solid var(--line);padding-left:14px}
.lang{margin-left:auto;display:flex;background:var(--surf2);border:1px solid var(--line);border-radius:10px;padding:3px}
.lang button{border:0;background:none;border-radius:7px;padding:3px 10px;cursor:pointer;font:600 12.5px var(--mono);color:var(--muted);transition:background .25s,color .25s}
.lang button.on{background:var(--surf);color:var(--ink);box-shadow:var(--sh1)}
.wrap{max-width:1060px;margin:0 auto;padding:34px clamp(16px,3vw,36px) 80px}
h1{font:600 clamp(28px,3.4vw,40px)/1.08 var(--display);letter-spacing:-.022em;margin:0}
.lede{font-size:17px;color:var(--ink2);margin:10px 0 0;max-width:64ch}
.grid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:20px;margin-top:26px}
@media (max-width:860px){.grid{grid-template-columns:1fr}}
.card{background:var(--surf);border:1px solid var(--line);border-radius:20px;padding:20px 22px;box-shadow:var(--sh2)}
.cap{font:600 11px var(--mono);letter-spacing:.07em;text-transform:uppercase;color:var(--muted);display:flex;justify-content:space-between;gap:10px;align-items:center}
.cap .ix{font:600 11.5px var(--mono);color:var(--muted);background:var(--surf2);border:1px solid var(--line);border-radius:6px;padding:1px 7px;margin-right:8px;letter-spacing:0}
.row{display:flex;gap:8px;margin-top:12px}
input[type=text]{flex:1;border:1px solid var(--line2);background:var(--surf2);border-radius:11px;padding:9px 12px;font:13.5px var(--mono);
  box-shadow:inset 0 1px 2px rgba(60,45,20,.08);outline:none;transition:border-color .2s,box-shadow .2s}
input[type=text]:focus{border-color:var(--blue);box-shadow:0 0 0 3px var(--blue-bg)}
.btn{border:1px solid var(--line);background:var(--surf2);border-radius:11px;padding:8px 14px;cursor:pointer;box-shadow:var(--sh1);
  transition:transform .18s var(--ease),border-color .18s,box-shadow .18s}
.btn:hover:not(:disabled){transform:translateY(-1px);border-color:var(--line2);box-shadow:0 8px 16px -10px rgba(60,45,20,.45)}
.btn:disabled{opacity:.4;cursor:default}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
.chip{border:1px solid var(--line);background:var(--surf2);border-radius:12px;padding:7px 12px 7px 10px;cursor:pointer;text-align:left;display:flex;gap:9px;align-items:center;
  transition:background .25s,border-color .25s,color .25s,transform .18s var(--ease)}
.chip:hover{transform:translateY(-1px)}
.chip i{width:14px;height:14px;border-radius:4px;border:1.5px solid var(--line2);flex:none;transition:background .2s,border-color .2s;
  background:var(--surf) no-repeat center/10px}
.chip.on{background:var(--blue-bg);border-color:var(--blue-line)}
.chip.on i{background-color:var(--blue);border-color:var(--blue);
  background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10'%3E%3Cpath d='M1.5 5.2 4 7.6 8.6 2.6' fill='none' stroke='white' stroke-width='1.7' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")}
.chip b{font-weight:600;font-size:14px} .chip small{display:block;color:var(--muted);font-size:12px;font-family:var(--mono)}
.selinfo{margin-top:10px;font-size:13.5px;color:var(--muted);display:flex;gap:12px;align-items:center}
.selinfo button{border:0;background:none;color:var(--blue);cursor:pointer;padding:0}
.msg{font-size:13.5px;color:var(--red);margin-top:8px}
.modes{display:grid;gap:8px;margin-top:12px}
.mode{border:1px solid var(--line);background:var(--surf2);border-radius:14px;padding:11px 14px;cursor:pointer;text-align:left;display:grid;grid-template-columns:18px 1fr;gap:2px 12px;
  transition:background .25s,border-color .25s,box-shadow .25s}
.mode .dot{grid-row:span 2;width:18px;height:18px;border-radius:50%;border:1.5px solid var(--line2);margin-top:2px;background:var(--surf);transition:border .2s}
.mode.on{background:var(--surf);border-color:var(--ink);box-shadow:var(--sh2)}
.mode.on .dot{border:5.5px solid var(--ink)}
.mode b{font-weight:600}
.mode span{font-size:13px;color:var(--muted)}
.mode .st{grid-column:2;font:600 12px var(--mono);margin-top:4px}
.st.ok{color:var(--blue)} .st.no{color:var(--red)}
.mode.off{opacity:.55}
.go{display:flex;align-items:center;gap:20px;margin-top:22px;flex-wrap:wrap}
.run{border:0;border-radius:16px;padding:15px 26px 15px 22px;font:600 17px var(--display);background:var(--ink);color:#fff;cursor:pointer;display:flex;gap:12px;align-items:center;
  box-shadow:0 1px 0 rgba(255,255,255,.2) inset,0 14px 30px -14px rgba(20,15,5,.7);transition:transform .2s var(--ease),box-shadow .2s,background .3s}
.run:hover:not(:disabled){transform:translateY(-2px);box-shadow:0 1px 0 rgba(255,255,255,.2) inset,0 20px 36px -16px rgba(20,15,5,.75)}
.run:active:not(:disabled){transform:translateY(1px)}
.run:disabled{opacity:.35;cursor:default}
.run svg{width:16px;height:16px}
.est{font-size:14px;color:var(--muted)}
.est b{color:var(--ink);font-variant-numeric:tabular-nums}

/* live run */
.live{margin-top:26px;animation:rise .6s var(--ease) both}
@keyframes rise{from{opacity:0;transform:translateY(14px)}}
.lhead{display:flex;align-items:center;gap:18px;flex-wrap:wrap}
.lhead .t{font:600 19px var(--display);letter-spacing:-.01em;flex:1 1 280px}
.lhead .t small{display:block;font:13px var(--sans);color:var(--muted);letter-spacing:0;margin-top:2px}
.meters{display:flex;gap:10px}
.meter{background:linear-gradient(#f5f1e9,#fbf8f3);border-radius:12px;padding:7px 14px;min-width:96px;
  box-shadow:inset 0 1px 3px rgba(60,45,20,.16),inset 0 0 0 1px rgba(60,45,20,.06)}
.meter b{display:block;font:600 21px var(--mono);font-variant-numeric:tabular-nums;letter-spacing:-.02em}
.meter span{font-size:11.5px;color:var(--muted);font-family:var(--mono);text-transform:uppercase;letter-spacing:.06em}
.stop{border:1px solid var(--red-line);background:var(--red-bg);color:var(--red);border-radius:11px;padding:8px 14px;cursor:pointer;font-weight:600}
.overall{height:8px;border-radius:4px;background:var(--grey-bg);margin:18px 0 6px;overflow:hidden;box-shadow:inset 0 1px 2px rgba(60,45,20,.14)}
.overall i{display:block;height:100%;width:0;background:var(--ink);border-radius:4px;transition:width .8s var(--ease)}
.live.fail .overall i{background:var(--red)}
.prow{display:grid;grid-template-columns:minmax(0,1fr) minmax(220px,42%);gap:8px 22px;align-items:center;padding:13px 0;border-top:1px solid var(--line)}
.prow:first-of-type{border-top:0}
@media (max-width:700px){.prow{grid-template-columns:1fr}}
.prow .nm{font-weight:600;font-size:15px;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.prow .nm small{font:12px var(--mono);color:var(--muted);font-weight:400}
.prow .dt{font-size:13px;color:var(--muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;transition:color .3s}
.prow.fin .dt{color:var(--ink2)}
.prow.err .dt{color:var(--red)}
.track{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:5px}
.seg{height:30px;border-radius:9px;background:var(--grey-bg);position:relative;overflow:hidden;
  box-shadow:inset 0 1px 2px rgba(60,45,20,.12);display:grid;place-items:center;font:600 11px var(--mono);color:var(--muted);letter-spacing:.02em}
.seg span{position:relative;z-index:1;transition:color .35s}
.seg::before{content:"";position:absolute;inset:0;background:var(--ink);transform:scaleX(0);transform-origin:left;transition:transform .7s var(--ease)}
.seg.on::before{background:linear-gradient(90deg,var(--blue) 0%,#6d8bf0 50%,var(--blue) 100%) 0 0/200% 100%;transform:scaleX(1);animation:flow 1.6s linear infinite}
.seg.ok::before{transform:scaleX(1)}
.seg.on span,.seg.ok span{color:#fff}
.seg.bad::before{background:var(--red);transform:scaleX(1)}
.seg.bad span{color:#fff}
@keyframes flow{to{background-position:-200% 0}}
details.log{margin-top:16px;border-top:1px dashed var(--line);padding-top:12px}
details.log summary{cursor:pointer;color:var(--muted);font-size:13.5px}
details.log pre{max-height:320px;overflow:auto;background:#1b1a17;color:#e9e4da;border-radius:12px;padding:12px 14px;font:12px/1.5 var(--mono);margin:10px 0 0;white-space:pre-wrap;overflow-wrap:anywhere}
.done{margin-top:18px;border-radius:16px;padding:16px 18px;display:flex;gap:16px;align-items:center;flex-wrap:wrap;
  background:var(--blue-bg);border:1px solid var(--blue-line);animation:rise .6s var(--ease) both}
.done.fail{background:var(--red-bg);border-color:var(--red-line)}
.done .t{flex:1 1 260px;font-weight:600}
.done .t small{display:block;font-weight:400;color:var(--ink2);font-size:13.5px}
.open{border:0;border-radius:12px;padding:11px 18px;background:var(--blue);color:#fff;font-weight:600;cursor:pointer;
  box-shadow:0 12px 24px -14px rgba(42,85,229,.9);transition:transform .2s var(--ease)}
.open:hover{transform:translateY(-2px)}
.runs{margin-top:30px}
.runs h2{font:600 18px var(--display);margin:0 0 4px}
.runs p{margin:0 0 10px;color:var(--muted);font-size:13.5px}
.rlist{display:grid;gap:8px}
.ritem{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:14px;align-items:center;background:var(--surf);border:1px solid var(--line);border-radius:14px;padding:10px 14px;box-shadow:var(--sh1)}
.ritem b{font:600 13.5px var(--mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ritem small{color:var(--muted);font-size:13px;white-space:nowrap}

/* the viewer opens over the launcher */
#ov{position:fixed;inset:0;z-index:20;background:var(--bg);display:flex;flex-direction:column;
  transform:translateY(100%);transition:transform .7s var(--ease);visibility:hidden}
#ov.on{transform:none;visibility:visible}
#ov .bar{height:44px;flex:none;display:flex;align-items:center;gap:14px;padding:0 14px;background:#1b1a17;color:#efe9dd;font-size:13.5px}
#ov .bar button,#ov .bar a{border:0;background:rgba(255,255,255,.1);color:#fff;border-radius:8px;padding:5px 11px;cursor:pointer;text-decoration:none;font-size:13px}
#ov .bar span{flex:1;opacity:.75;font-family:var(--mono);font-size:12.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#ov iframe{flex:1;border:0;width:100%;background:var(--bg)}
@media (prefers-reduced-motion:reduce){*,*::before{animation:none !important;transition:none !important}}
</style>
</head>
<body>
<header>
  <div class="mark" aria-hidden="true"><i></i><i class="e"></i><i></i><i class="e"></i><i class="o"></i><i class="e"></i><i></i><i class="e"></i><i></i></div>
  <b data-t="brand"></b><span class="s" data-t="tag"></span>
  <div class="lang" role="group" aria-label="Language"><button data-lang="es">ES</button><button data-lang="en">EN</button></div>
</header>
<div class="wrap">
  <h1 data-t="h1"></h1>
  <p class="lede" data-t="lede"></p>
  <div class="grid" id="setup">
    <section class="card">
      <div class="cap"><span><span class="ix">1</span><span data-t="coll"></span></span><span id="ncoll"></span></div>
      <div class="row"><input type="text" id="coll" spellcheck="false" autocomplete="off"><button class="btn" id="reload" data-t="load"></button></div>
      <div class="msg" id="collmsg" hidden></div>
      <div class="chips" id="chips"></div>
      <div class="selinfo"><span id="selinfo"></span><button id="selall" data-t="all"></button><button id="selnone" data-t="none"></button></div>
    </section>
    <section class="card">
      <div class="cap"><span><span class="ix">2</span><span data-t="engine"></span></span></div>
      <div class="modes" id="modes"></div>
    </section>
  </div>
  <div class="go">
    <button class="run" id="run"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.5v11l9.5-5.5z" fill="currentColor"/></svg><span data-t="run"></span></button>
    <div class="est" id="est"></div>
  </div>
  <section class="card live" id="live" hidden>
    <div class="lhead">
      <div class="t"><span id="ltitle"></span><small id="lsub"></small></div>
      <div class="meters">
        <div class="meter"><b id="mtime">0:00</b><span data-t="mtime"></span></div>
        <div class="meter" id="mcostbox"><b id="mcost">$0.000</b><span data-t="mcost"></span></div>
        <div class="meter"><b id="mdone">0/0</b><span data-t="mdone"></span></div>
      </div>
      <button class="stop" id="stop" data-t="stop"></button>
    </div>
    <div class="overall"><i id="bar"></i></div>
    <div id="rows"></div>
    <div id="donebox"></div>
    <details class="log"><summary data-t="log"></summary><pre id="log"></pre></details>
  </section>
  <section class="runs" id="runs" hidden>
    <h2 data-t="prev"></h2><p data-t="prevsub"></p>
    <div class="rlist" id="rlist"></div>
  </section>
</div>
<div id="ov" aria-hidden="true">
  <div class="bar"><button id="back" data-t="back"></button><span id="ovname"></span><a id="ovtab" target="_blank" rel="noopener" data-t="newtab"></a></div>
  <iframe id="frame" title="viewer"></iframe>
</div>
<script>
"use strict";
const TOKEN = "__TOKEN__";
const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const T = {
  es: {
    brand:"Revisor trazable", tag:"Lanzador de la demo",
    h1:"Revisa la colección con un clic",
    lede:"Elige los artículos y el motor, pulsa Ejecutar y mira cada etapa en vivo. Al terminar se abre el visor con los dossiers.",
    coll:"Colección", load:"Cargar", all:"Todos", none:"Ninguno", engine:"Motor",
    sel:(a,b)=>`${a} de ${b} artículos`, papers:n=>`${n} artículo${n===1?"":"s"}`,
    nocoll:"No se encontró la carpeta o no tiene artículos.",
    m_anthropic:["Claude Haiku 5.5","API de Anthropic · el modo con el que se midieron los resultados"],
    m_gemini:["Gemini","API de Google"],
    m_local:["Modelo local (Ollama)","Gratis y sin internet; mucho más lento y menos preciso"],
    m_check:["Solo comprobación","Gratis, sin IA: lee cada PDF y archivo de datos y corre los chequeos numéricos"],
    keyenv:"✓ clave detectada", keyfile:"✓ clave leída del archivo al ejecutar",
    nokey:"Falta la clave: define ANTHROPIC_API_KEY o inicia con --key-file", nogkey:"Falta GEMINI_API_KEY",
    noollama:"Ollama no responde en este equipo",
    run:"Ejecutar revisión", running:"Revisión en curso…",
    est_anthropic:(n,c)=>`Estimado: <b>≈ $${c}</b> y unos <b>3 min</b> · los ${n} artículos se revisan en paralelo`,
    est_gemini:n=>`Revisa ${n} artículo${n===1?"":"s"} en paralelo con la API de Google`,
    est_local:n=>`<b>Gratis</b> · varios minutos por artículo, uno a la vez`,
    est_check:n=>`<b>Gratis</b> · menos de un minuto · no genera dossiers`,
    mtime:"tiempo", mcost:"costo", mdone:"listos", stop:"Detener", log:"Ver el registro completo",
    t_run:(n,m)=>`Revisando ${n} artículo${n===1?"":"s"}`, t_check:n=>`Comprobando ${n} artículo${n===1?"":"s"}`,
    s_run:m=>`Motor: ${m} · cada artículo pasa por lectura, análisis, verificación y dossier`,
    s_check:"Lectura de PDFs y datos + chequeos numéricos, sin modelo",
    stages:["Lectura","Análisis","Verificación","Dossier"], cstages:["Resumen","Visor"], chk:["Lectura"],
    coll_row:"Toda la colección", coll_sub:"Resumen comparado y visor interactivo",
    wait:"En espera", reading:"Leyendo PDFs, tablas y código…",
    analysing:"Extrayendo afirmaciones, buscando errores y reproduciendo en Python…",
    step:(n,p)=>`Paso ${n} en Python: ${p}`,
    hunt:n=>`Búsqueda de errores: ${n} problema${n==1?"":"s"} con cita verificada · segundo revisor…`,
    verified:(k,n)=>`El segundo revisor confirmó ${k} de ${n} problemas · escribiendo el dossier…`,
    pdone:(s,c,k)=>`Listo en ${s} s · $${c} · ${k} citas verificadas`,
    reused:"Dossier reutilizado de una ejecución anterior",
    perr:"Error: se escribió un dossier de respaldo", warn:"Aviso",
    chkdone:(a,b,f)=>`${a} · ${b} · ${f} alertas numéricas`,
    csum:"Escribiendo el resumen de la colección…", cview:"Construyendo el visor…",
    cdone:n=>`Visor listo · ${n} citas enlazadas`,
    d_ok:(t,c,n)=>[`Listo en ${t}`, `${n} dossier${n===1?"":"s"} · costo estimado ${c} · cada cita abre su página o celda`],
    d_chk:(n,p)=>[`Comprobación completa`, `${n} artículo${n===1?"":"s"} leído${n===1?"":"s"} · ${p==="OK"?"sin problemas":p.replace("problem(s)","problema(s)")} · el detalle está en el registro`],
    pages:n=>`${n} páginas`,
    d_fail:["La ejecución terminó con un error","Abre el registro completo para ver el motivo."],
    d_stop:["Ejecución detenida",""],
    open:"Abrir los resultados", back:"← Volver al lanzador", newtab:"Abrir en otra pestaña",
    prev:"Resultados anteriores", prevsub:"Ejecuciones ya terminadas en la carpeta outputs.",
    rinfo:(p,s,c)=>[p!=null?`${p} artículo${p===1?"":"s"}`:"", s!=null?fmtDur(s):"", c!=null?`$${Number(c).toFixed(3)}`:""].filter(Boolean).join(" · "),
    ropen:"Abrir", busy:"Ya hay una revisión en curso.", errkey:"Falta la clave de la API.", errp:"Elige al menos un artículo.",
  },
  en: {
    brand:"Traceable reviewer", tag:"Demo launcher",
    h1:"Review the collection in one click",
    lede:"Pick the papers and the engine, press Run and watch every stage live. When it ends, the viewer opens with the dossiers.",
    coll:"Collection", load:"Load", all:"All", none:"None", engine:"Engine",
    sel:(a,b)=>`${a} of ${b} papers`, papers:n=>`${n} paper${n===1?"":"s"}`,
    nocoll:"Folder not found, or it holds no papers.",
    m_anthropic:["Claude Haiku 5.5","Anthropic API · the mode the results were measured with"],
    m_gemini:["Gemini","Google API"],
    m_local:["Local model (Ollama)","Free and offline; much slower and less accurate"],
    m_check:["Check only","Free, no AI: reads every PDF and data file and runs the numeric checks"],
    keyenv:"✓ key found", keyfile:"✓ key read from the file at run time",
    nokey:"No key: set ANTHROPIC_API_KEY or start with --key-file", nogkey:"No GEMINI_API_KEY",
    noollama:"Ollama is not answering on this computer",
    run:"Run the review", running:"Review running…",
    est_anthropic:(n,c)=>`Estimate: <b>≈ $${c}</b> and about <b>3 min</b> · the ${n} papers are reviewed in parallel`,
    est_gemini:n=>`Reviews ${n} paper${n===1?"":"s"} in parallel with the Google API`,
    est_local:n=>`<b>Free</b> · several minutes per paper, one at a time`,
    est_check:n=>`<b>Free</b> · under a minute · writes no dossiers`,
    mtime:"time", mcost:"cost", mdone:"done", stop:"Stop", log:"Show the full log",
    t_run:(n,m)=>`Reviewing ${n} paper${n===1?"":"s"}`, t_check:n=>`Checking ${n} paper${n===1?"":"s"}`,
    s_run:m=>`Engine: ${m} · each paper goes through reading, analysis, verification and dossier`,
    s_check:"Reading PDFs and data + numeric checks, no model",
    stages:["Read","Analyse","Verify","Dossier"], cstages:["Summary","Viewer"], chk:["Read"],
    coll_row:"Whole collection", coll_sub:"Cross-paper summary and interactive viewer",
    wait:"Waiting", reading:"Reading PDFs, tables and code…",
    analysing:"Extracting claims, hunting errors and reproducing in Python…",
    step:(n,p)=>`Python step ${n}: ${p}`,
    hunt:n=>`Error hunt: ${n} problem${n==1?"":"s"} with a verified citation · second referee…`,
    verified:(k,n)=>`The second referee confirmed ${k} of ${n} problems · writing the dossier…`,
    pdone:(s,c,k)=>`Done in ${s} s · $${c} · ${k} verified citations`,
    reused:"Dossier reused from an earlier run",
    perr:"Error: a fallback dossier was written", warn:"Warning",
    chkdone:(a,b,f)=>`${a} · ${b} · ${f} numeric flags`,
    csum:"Writing the collection summary…", cview:"Building the viewer…",
    cdone:n=>`Viewer ready · ${n} citations linked`,
    d_ok:(t,c,n)=>[`Done in ${t}`, `${n} dossier${n===1?"":"s"} · estimated cost ${c} · every citation opens its page or cell`],
    d_chk:(n,p)=>[`Check complete`, `${n} paper${n===1?"":"s"} read · ${p==="OK"?"no problems":p} · details in the log`],
    pages:n=>`${n} pages`,
    d_fail:["The run ended with an error","Open the full log to see why."],
    d_stop:["Run stopped",""],
    open:"Open the results", back:"← Back to the launcher", newtab:"Open in a new tab",
    prev:"Earlier results", prevsub:"Finished runs in the outputs folder.",
    rinfo:(p,s,c)=>[p!=null?`${p} paper${p===1?"":"s"}`:"", s!=null?fmtDur(s):"", c!=null?`$${Number(c).toFixed(3)}`:""].filter(Boolean).join(" · "),
    ropen:"Open", busy:"A review is already running.", errkey:"The API key is missing.", errp:"Pick at least one paper.",
  }
};
let LANG = localStorage.getItem("lang") || "es";
if (!T[LANG]) LANG = "es";
const t = (k, ...a) => { const v = T[LANG][k]; return typeof v === "function" ? v(...a) : v; };
function fmtTime(s){ s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return `${m}:${String(s % 60).padStart(2, "0")}`; }
function fmtDur(s){ s = Math.max(0, Math.round(s)); const m = Math.floor(s / 60); return m ? `${m} min ${String(s % 60).padStart(2, "0")} s` : `${s} s`; }
const pretty = id => String(id).replace(/^\d+[_\s-]*/, "").replace(/_/g, " ");

let S = null;               // server state
let sel = new Set();        // selected papers
let mode = null;
let es = null;              // event source
let R = null;               // live run model
let clock = null;

function applyLang(){
  document.documentElement.lang = LANG;
  document.querySelectorAll("[data-t]").forEach(el => { el.textContent = t(el.dataset.t); });
  document.querySelectorAll(".lang button").forEach(b => b.classList.toggle("on", b.dataset.lang === LANG));
  if (S){ renderPapers(); renderModes(); renderEst(); renderRuns(); }
  if (R){ renderRunHead(); R.rows.forEach(paintRow); paintColl(); if (R.final) renderDone(R.final); }
}
document.querySelectorAll(".lang button").forEach(b => b.onclick = () => { LANG = b.dataset.lang; localStorage.setItem("lang", LANG); applyLang(); });

async function load(){
  S = await (await fetch("/api/state")).json();
  $("#coll").value = S.collection || "";
  sel = new Set(S.papers);
  const order = ["anthropic", "gemini", "local", "check"];
  mode = order.find(m => available(m)) || "check";
  applyLang();
  if (S.job && S.job.status !== "idle") attach(S.job);
}
function available(m){
  if (m === "anthropic") return !!S.keys.anthropic;
  if (m === "gemini") return !!S.keys.gemini;
  if (m === "local") return !!(S.ollama && S.ollama.length);
  return true;
}
function renderPapers(){
  const box = $("#chips");
  box.innerHTML = S.papers.map(p => `<button class="chip${sel.has(p) ? " on" : ""}" data-p="${esc(p)}"><i></i><span><b>${esc(pretty(p))}</b><small>${esc(p.match(/^\d+/)?.[0] || "")}</small></span></button>`).join("");
  $("#ncoll").textContent = t("papers", S.papers.length);
  $("#selinfo").textContent = t("sel", sel.size, S.papers.length);
  $("#collmsg").hidden = !!S.papers.length;
  $("#collmsg").textContent = t("nocoll");
  renderEst();
}
$("#chips").onclick = e => {
  const b = e.target.closest(".chip"); if (!b || busy()) return;
  const p = b.dataset.p; sel.has(p) ? sel.delete(p) : sel.add(p);
  b.classList.toggle("on", sel.has(p));
  $("#selinfo").textContent = t("sel", sel.size, S.papers.length); renderEst();
};
$("#selall").onclick = () => { if (busy()) return; sel = new Set(S.papers); renderPapers(); };
$("#selnone").onclick = () => { if (busy()) return; sel = new Set(); renderPapers(); };
async function reloadColl(){
  const c = $("#coll").value.trim();
  const r = await (await fetch("/api/papers?c=" + encodeURIComponent(c))).json();
  S.collection = c; S.papers = r.papers; sel = new Set(r.papers); renderPapers();
}
$("#reload").onclick = reloadColl;
$("#coll").addEventListener("keydown", e => { if (e.key === "Enter") reloadColl(); });

function renderModes(){
  const ms = ["anthropic", "local", "check"];
  if (S.keys.gemini) ms.splice(1, 0, "gemini");
  $("#modes").innerHTML = ms.map(m => {
    const [name, desc] = t("m_" + m);
    let st = "";
    if (m === "anthropic") st = S.keys.anthropic ? `<div class="st ok">${t(S.keys.anthropic === "file" ? "keyfile" : "keyenv")}</div>` : `<div class="st no">${t("nokey")}</div>`;
    if (m === "gemini") st = S.keys.gemini ? `<div class="st ok">${t("keyenv")}</div>` : `<div class="st no">${t("nogkey")}</div>`;
    if (m === "local") st = S.ollama && S.ollama.length ? `<div class="st ok">✓ ${esc(S.ollama[0])}</div>` : `<div class="st no">${t("noollama")}</div>`;
    return `<button class="mode${m === mode ? " on" : ""}${available(m) ? "" : " off"}" data-m="${m}"><span class="dot"></span><b>${esc(name)}</b><span>${esc(desc)}</span>${st}</button>`;
  }).join("");
}
$("#modes").onclick = e => {
  const b = e.target.closest(".mode"); if (!b || busy()) return;
  mode = b.dataset.m; renderModes(); renderEst();
};
function renderEst(){
  const n = sel.size;
  $("#est").innerHTML = n ? t("est_" + mode, n, (n * 0.04).toFixed(2)) : esc(t("errp"));
  $("#run").disabled = busy() || !n || !available(mode);
}
function renderRuns(){
  const runs = S.runs || [];
  $("#runs").hidden = !runs.length;
  $("#rlist").innerHTML = runs.map(r => `<div class="ritem"><b>${esc(r.name)}</b><small>${esc(t("rinfo", r.papers, r.seconds, r.cost))}</small><button class="btn" data-open="${esc(r.name)}">${t("ropen")}</button></div>`).join("");
}
$("#rlist").onclick = e => { const b = e.target.closest("[data-open]"); if (b) openViewer(`/runs/${encodeURIComponent(b.dataset.open)}/index.html`, b.dataset.open); };

const busy = () => !!(R && !R.final);

async function start(){
  if (busy()) return;
  const body = {collection: $("#coll").value.trim(), mode, papers: [...sel], model: mode === "local" && S.ollama ? S.ollama[0] : ""};
  const r = await fetch("/api/run", {method: "POST", headers: {"Content-Type": "application/json", "X-Token": TOKEN}, body: JSON.stringify(body)});
  const j = await r.json();
  if (!r.ok){ $("#est").textContent = j.error === "busy" ? t("busy") : j.error === "key" ? t("errkey") : j.error === "papers" ? t("errp") : t("nocoll"); return; }
  attach(j.job);
  $("#live").scrollIntoView({behavior: "smooth", block: "start"});
}
$("#run").onclick = start;
$("#stop").onclick = () => fetch("/api/stop", {method: "POST", headers: {"X-Token": TOKEN}, body: "{}"});

/* ---- live run: one row per paper, four stages each, driven by the run's own log lines ---- */
function attach(job){
  if (es) es.close();
  const check = job.mode === "check";
  R = {job, check, rows: job.papers.map(id => ({id, st: 0, on: false, detail: "", state: "", steps: 0})),
       coll: {st: 0, on: false, detail: ""}, cost: 0, final: null, model: job.model || "", skew: Date.now() / 1000 - job.now};
  $("#live").hidden = false; $("#live").classList.remove("fail");
  $("#log").textContent = ""; $("#donebox").innerHTML = "";
  $("#mcostbox").hidden = check;
  $("#rows").innerHTML = R.rows.map((r, i) => rowHTML(i, r.id)).join("") + (check ? "" : rowHTML("c", null));
  R.rows.forEach(paintRow); paintColl(); renderRunHead();
  $("#run").disabled = true; $("#stop").hidden = false;
  document.querySelectorAll("#setup .chip, #setup .mode").forEach(b => b.style.pointerEvents = "none");
  clearInterval(clock);
  clock = setInterval(tick, 250); tick();
  es = new EventSource("/api/events");
  es.onmessage = e => onLine(JSON.parse(e.data));
  es.addEventListener("end", e => { es.close(); es = null; finish(JSON.parse(e.data)); });
}
function rowHTML(i, id){
  const segs = i === "c" ? t("cstages") : R.check ? t("chk") : t("stages");
  const name = i === "c" ? `<span>${esc(t("coll_row"))}</span>` : `<span>${esc(pretty(id))}</span><small>${esc(id)}</small>`;
  return `<div class="prow" id="row-${i}"><div><div class="nm">${name}</div><div class="dt"></div></div><div class="track">${segs.map(s => `<div class="seg"><span>${esc(s)}</span></div>`).join("")}</div></div>`;
}
function paintTrack(el, st, on, bad){
  el.querySelectorAll(".seg").forEach((s, i) => {
    s.classList.toggle("ok", i < st);
    s.classList.toggle("on", i === st && on && !bad);
    s.classList.toggle("bad", i === st && bad);
  });
}
function paintRow(r, i){
  i = i ?? R.rows.indexOf(r);
  const el = $("#row-" + i); if (!el) return;
  const segs = el.querySelectorAll(".seg span"), names = R.check ? t("chk") : t("stages");
  segs.forEach((s, k) => s.textContent = names[k]);
  el.querySelector(".nm small") && (el.querySelector(".nm small").textContent = r.id);
  el.querySelector(".dt").textContent = r.detail ? (typeof r.detail === "function" ? r.detail() : r.detail) : t("wait");
  el.classList.toggle("fin", r.state === "done");
  el.classList.toggle("err", r.state === "err");
  paintTrack(el, r.st, r.on, r.state === "err");
}
function paintColl(){
  const el = $("#row-c"); if (!el) return;
  el.querySelector(".nm span").textContent = t("coll_row");
  el.querySelectorAll(".seg span").forEach((s, k) => s.textContent = t("cstages")[k]);
  el.querySelector(".dt").textContent = R.coll.detail ? R.coll.detail() : t("coll_sub");
  el.classList.toggle("fin", R.coll.st >= 2);
  paintTrack(el, R.coll.st, R.coll.on, false);
}
function renderRunHead(){
  const n = R.rows.length;
  $("#ltitle").textContent = R.check ? t("t_check", n) : t("t_run", n);
  $("#lsub").textContent = R.check ? t("s_check") : t("s_run", R.model || R.job.mode);
  $("#mdone").textContent = `${R.rows.filter(r => r.state).length}/${n}`;
  $("#mcost").textContent = "$" + R.cost.toFixed(3);
  const per = R.check ? 1 : 4, total = n * per + (R.check ? 0 : 2);
  const doneUnits = R.rows.reduce((a, r) => a + Math.min(per, r.st + (r.on ? .5 : 0)), 0) + (R.check ? 0 : R.coll.st + (R.coll.on ? .5 : 0));
  $("#bar").style.width = (R.final && R.final.status === "done" ? 100 : Math.min(98, 100 * doneUnits / total)) + "%";
}
function tick(){
  if (!R) return;
  const end = R.final ? R.final.ended : Date.now() / 1000 - R.skew;
  $("#mtime").textContent = fmtTime((end || 0) - R.job.started);
}
function rowFor(name){
  let i = R.rows.findIndex(r => r.id === name);
  if (i < 0) i = R.rows.findIndex(r => r.id.startsWith(name) || name.startsWith(r.id));
  return i < 0 ? null : R.rows[i];
}
function onLine(line){
  const pre = $("#log");
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
  pre.append(line + "\n");
  if (atEnd) pre.scrollTop = pre.scrollHeight;
  const body = line.replace(/^\d\d:\d\d:\d\d /, "");
  let m, r;
  const set = (row, patch) => { Object.assign(row, patch); paintRow(row); };
  if ((m = body.match(/^Reviewing \d+ paper\(s\) from .* with (\S+), \d+ in parallel/))){ R.model = m[1].replace(/^anthropic:|^local:|^gemini:/, ""); }
  else if ((m = body.match(/^\[([^\]]+)\] ingesting/)) && (r = rowFor(m[1]))) set(r, {st: 0, on: true, detail: () => t("reading")});
  else if ((m = body.match(/^\[([^\]]+)\] (extraction, error hunt|stage 1|stage 2)/)) && (r = rowFor(m[1]))){ if (r.st < 1) set(r, {st: 1, on: true, detail: () => t("analysing")}); }
  else if ((m = body.match(/^\s*\[([^\]]+)\] step (\d+): (.*?)\s*->\s*(ok|error)\s*$/)) && (r = rowFor(m[1]))){ const n = m[2], p = m[3]; if (r.st <= 1) set(r, {st: 1, on: true, steps: +n, detail: () => t("step", n, p)}); }
  else if ((m = body.match(/^\[([^\]]+)\] error hunt.*?\): (\d+) problem/)) && (r = rowFor(m[1]))){ const n = m[2]; set(r, {st: 2, on: true, detail: () => t("hunt", n)}); }
  else if ((m = body.match(/^\[([^\]]+)\] verifier: (\d+)\/(\d+)/)) && (r = rowFor(m[1]))){ const k = m[2], n = m[3]; set(r, {st: 3, on: true, detail: () => t("verified", k, n)}); }
  else if ((m = body.match(/^\[([^\]]+)\] done in ([\d.]+)s, \$([\d.]+), citations kept (\d+)/)) && (r = rowFor(m[1]))){
    const [s, c, k] = [m[2], m[3], m[4]]; R.cost += +c;
    set(r, {st: 4, on: false, state: r.state === "err" ? "err" : "done", detail: r.state === "err" ? r.detail : () => t("pdone", Math.round(+s), c, k)});
  }
  else if ((m = body.match(/^\[([^\]]+)\] reused existing dossier/)) && (r = rowFor(m[1]))) set(r, {st: 4, on: false, state: "done", detail: () => t("reused")});
  else if ((m = body.match(/^\[([^\]]+)\] (ERROR|fatal)/)) && (r = rowFor(m[1]))) set(r, {state: "err", detail: () => t("perr")});
  else if ((m = body.match(/^\[([^\]]+)\] (EMPTY|CANNOT READ):? ?(.*)/)) && (r = rowFor(m[1]))){ const w = m[3]; set(r, {st: 0, on: false, state: "err", detail: m[2] + (w ? ": " + w : "")}); }
  else if ((m = body.match(/^\[([^\]]+)\] main=.*? \| (\d+) PDF\(s\), (\d+) pages, ([\d,]+) chars .*numeric-check flags (\d+)(.*)$/)) && (r = rowFor(m[1]))){
    const [np, pg, f, w] = [m[2], m[3], m[5], m[6]];
    set(r, {st: 1, on: false, state: /WARNING/.test(w) ? "err" : "done",
            detail: /WARNING/.test(w) ? "⚠ " + w.replace(/^\s*\|\s*WARNING:\s*/, "") : () => t("chkdone", np + " PDF", t("pages", pg), f)});
  }
  else if ((m = body.match(/^Checked \d+ paper folder\(s\) in [\d.]+ s: (.*)$/))){ R.checked = m[1]; }
  else if (/^Collection summary/.test(body)){ Object.assign(R.coll, {st: 0, on: true, detail: () => t("csum")}); paintColl(); }
  else if ((m = body.match(/^Viewer: .*\((\d+) citations linked/))){ const n = m[1]; Object.assign(R.coll, {st: 2, on: false, detail: () => t("cdone", n)}); paintColl(); }
  else if ((m = body.match(/^Done: .*est\. \$([\d.]+)/))){ R.cost = +m[1]; }
  renderRunHead();
}
function finish(job){
  R.final = job; clearInterval(clock); tick();
  if (job.status === "done" && !R.check){ R.coll.st = Math.max(R.coll.st, 2); R.coll.on = false; paintColl(); }
  if (job.status === "done" && R.check) R.rows.forEach(r => { if (!r.state){ r.state = "done"; r.st = 1; paintRow(r); } });
  if (job.status !== "done") R.rows.forEach(r => { if (r.on){ r.on = false; paintRow(r); } });
  $("#live").classList.toggle("fail", job.status !== "done");
  $("#stop").hidden = true;
  renderRunHead(); renderDone(job);
  document.querySelectorAll("#setup .chip, #setup .mode").forEach(b => b.style.pointerEvents = "");
  renderEst();
  fetch("/api/state").then(r => r.json()).then(s => { S.runs = s.runs; S.keys = s.keys; renderRuns(); });
  if (job.viewer) setTimeout(() => openViewer(job.viewer, job.out), 900);
}
function renderDone(job){
  let txt, cls = "done";
  if (job.status === "done") txt = R.check ? t("d_chk", R.rows.length, R.checked || "OK") : t("d_ok", fmtDur((job.ended || 0) - job.started), "$" + R.cost.toFixed(3), R.rows.length);
  else if (job.status === "stopped"){ txt = t("d_stop"); cls += " fail"; }
  else {  // say why right away: the run's last line is usually the reason (e.g. the API refused the key)
    const last = ($("#log").textContent.trim().split("\n").filter(Boolean).pop() || "").replace(/^\d\d:\d\d:\d\d /, "");
    txt = [t("d_fail")[0], last ? last.slice(0, 260) : t("d_fail")[1]]; cls += " fail";
    document.querySelector("details.log").open = true;
  }
  $("#donebox").innerHTML = `<div class="${cls}"><div class="t">${esc(txt[0])}<small>${esc(txt[1])}</small></div>${job.viewer ? `<button class="open" id="openres">${esc(t("open"))}</button>` : ""}</div>`;
  if (job.viewer) $("#openres").onclick = () => openViewer(job.viewer, job.out);
}
function openViewer(url, name){
  const u = url + "?lang=" + LANG;
  const f = $("#frame");
  if (f.dataset.src !== u){ f.dataset.src = u; f.src = u; }
  $("#ovname").textContent = "outputs/" + name;
  $("#ovtab").href = u;
  $("#ov").classList.add("on"); $("#ov").setAttribute("aria-hidden", "false");
  document.body.style.overflow = "hidden";
  f.onload = () => { try { f.contentWindow.focus(); } catch (e) {} };
  setTimeout(() => { try { f.contentWindow.focus(); } catch (e) {} }, 750);
}
$("#back").onclick = () => { $("#ov").classList.remove("on"); $("#ov").setAttribute("aria-hidden", "true"); document.body.style.overflow = ""; };
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#ov").classList.contains("on")) $("#back").click(); });
load();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
