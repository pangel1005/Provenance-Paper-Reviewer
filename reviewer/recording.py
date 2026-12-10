"""Record every model reply of a run, and replay a recorded run without a key, a model call or any cost.

Provenance · AI Robotix Hackathon 2026 · pangel1005 · MIT
"""
from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from collections import defaultdict
from pathlib import Path

FILE = "model_responses.json.gz"


class ReplayMiss(RuntimeError):
    pass


def _ser(o):
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    return repr(o)


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=_ser).encode("utf-8")).hexdigest()


def _plain(m) -> str | None:
    """The text of a user message whose content is plain text (not a tool result), else None."""
    if not isinstance(m, dict) or m.get("role") != "user":
        return None
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list) and c and all(isinstance(b, dict) and b.get("type") == "text" for b in c):
        return "".join(b.get("text", "") for b in c)
    return None


def keys(provider: str, stage: str, request: dict) -> tuple[str, str]:
    """(exact key, loose key) of one request."""
    exact = _digest({"provider": provider, **request})
    msgs = request.get("messages") or []
    first = _plain(msgs[0]) if msgs else None
    last = _plain(msgs[-1]) if msgs else None
    loose = _digest({"provider": provider, "model": request.get("model"), "stage": stage,
                     "system": request.get("system"), "first": first, "n": len(msgs), "last": last})
    return exact, loose


class Recorder:
    """mode 'record'."""

    def __init__(self, mode: str = "record", path: Path | None = None):
        self.mode, self.path = mode, Path(path) if path else None
        self.lock = threading.Lock()
        self.replies: dict[str, dict] = {}
        self.by_loose: dict[str, list[str]] = defaultdict(list)
        self.used: set[str] = set()
        self.meta: dict = {}
        self.hits = {"exact": 0, "loose": 0}
        if mode == "replay":
            data = json.loads(gzip.decompress(self.path.read_bytes()).decode("utf-8"))
            self.meta = data.get("meta", {})
            for k, r in data["replies"].items():
                self.replies[k] = r
                self.by_loose[r["loose"]].append(k)

    @property
    def replaying(self) -> bool:
        return self.mode == "replay"

    def put(self, provider: str, stage: str, request: dict, response: dict):
        if self.mode != "record":
            return
        exact, loose = keys(provider, stage, request)
        with self.lock:
            self.replies[exact] = {"loose": loose, "stage": stage, "provider": provider, "t": round(time.time(), 1),
                                   "response": response}

    def get(self, provider: str, stage: str, request: dict) -> dict:
        exact, loose = keys(provider, stage, request)
        with self.lock:
            if exact in self.replies:
                self.used.add(exact)
                self.hits["exact"] += 1
                return self.replies[exact]["response"]
            for k in self.by_loose.get(loose, []):
                if k not in self.used:
                    self.used.add(k)
                    self.hits["loose"] += 1
                    return self.replies[k]["response"]
        raise ReplayMiss(f"the reply to this request ({stage}) is not in the recording: the papers, the settings or the "
                         "code differ from the recorded run")

    def save(self, out_dir: Path, meta: dict):
        if self.mode != "record" or not self.replies:
            return None
        path = Path(out_dir) / FILE
        with self.lock:
            data = {"meta": meta, "replies": self.replies}
        path.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False, default=_ser).encode("utf-8")))
        return path


RECORDER: Recorder | None = None
