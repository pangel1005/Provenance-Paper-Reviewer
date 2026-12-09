"""Record a page in headless Edge over the DevTools protocol: real-time steps, screencast frames -> mp4.

    python rec.py probe <url> <js>          -> prints the JS result (to explore the page)
    python rec.py scene <name>              -> records scenes/<name> as defined in scenes.py into clips/<name>.mp4
"""
import asyncio
import base64
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

import websockets

HERE = pathlib.Path(__file__).parent
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
FFMPEG = shutil.which("ffmpeg") or r"ffmpeg"
PORT = 9333
W, H = 1920, 1080
SCALE = 1.25  # CSS viewport 1536x864 rendered at 1920x1080: larger text

CURSOR = r"""
(() => {
  if (window.__cur) return;
  const c = document.createElement('div');
  c.id = '__cur';
  c.innerHTML = '<svg width="34" height="34" viewBox="0 0 24 24"><path d="M4 2 L4 20 L9 15 L12.5 22 L15.5 20.6 L12 13.8 L19 13.8 Z" fill="#fff" stroke="#111" stroke-width="1.3" stroke-linejoin="round"/></svg>';
  Object.assign(c.style, {position:'fixed', left:'0', top:'0', zIndex: 2147483647, pointerEvents:'none',
    transform:'translate(1200px, 760px)', transition:'transform 0.9s cubic-bezier(.45,.05,.25,1)', filter:'drop-shadow(0 2px 4px rgba(0,0,0,.5))'});
  const r = document.createElement('div');
  Object.assign(r.style, {position:'fixed', left:'0', top:'0', width:'44px', height:'44px', marginLeft:'-22px', marginTop:'-22px',
    borderRadius:'50%', border:'2px solid rgba(200,190,255,.9)', zIndex: 2147483646, pointerEvents:'none', opacity:'0'});
  document.body.appendChild(c); document.body.appendChild(r);
  window.__cur = {c, r, x:1500, y:900};
})();
"""

HELPERS = r"""
window.__find = (sel, text, nth) => {
  const els = [...document.querySelectorAll(sel)].filter(e => !text || (e.textContent || '').includes(text))
    .filter(e => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0; });
  return els[nth || 0] || null;
};
window.__moveTo = (el, dur) => {
  if (!window.__cur) return;
  const b = el.getBoundingClientRect();
  const x = b.left + Math.min(b.width / 2, 60), y = b.top + b.height / 2;
  __cur.c.style.transition = `transform ${dur || 0.9}s cubic-bezier(.45,.05,.25,1)`;
  __cur.c.style.transform = `translate(${x - 4}px, ${y - 2}px)`;
  __cur.x = x; __cur.y = y;
};
window.__ripple = () => {
  if (!window.__cur) return;
  const r = __cur.r;
  r.animate([{transform:`translate(${__cur.x}px,${__cur.y}px) scale(.4)`, opacity:1},
             {transform:`translate(${__cur.x}px,${__cur.y}px) scale(1.4)`, opacity:0}], {duration: 550, easing:'ease-out'});
};
window.__smooth = (y, ms) => new Promise(res => {
  const y0 = window.scrollY, t0 = performance.now(), d = ms || 1200;
  const f = t => { const k = Math.min(1, (t - t0) / d), e = k < .5 ? 2*k*k : 1 - Math.pow(-2*k + 2, 2) / 2;
    window.scrollTo(0, y0 + (y - y0) * e); k < 1 ? requestAnimationFrame(f) : res(); };
  requestAnimationFrame(f);
});
"""


class Tab:
    def __init__(self, ws):
        self.ws, self.n, self.waiters, self.frames = ws, 0, {}, []
        self.recording = False

    async def pump(self):
        async for raw in self.ws:
            m = json.loads(raw)
            if "id" in m and m["id"] in self.waiters:
                self.waiters.pop(m["id"]).set_result(m)
            elif m.get("method") == "Page.screencastFrame":
                p = m["params"]
                if self.recording:
                    self.frames.append((p["metadata"]["timestamp"], p["data"]))
                asyncio.ensure_future(self.send("Page.screencastFrameAck", sessionId=p["sessionId"]))

    async def send(self, method, **params):
        self.n += 1
        fut = asyncio.get_event_loop().create_future()
        self.waiters[self.n] = fut
        await self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        m = await fut
        if "error" in m:
            raise RuntimeError(f"{method}: {m['error']}")
        return m.get("result", {})

    async def js(self, expr, await_promise=True):
        r = await self.send("Runtime.evaluate", expression=expr, awaitPromise=await_promise, returnByValue=True)
        if r.get("exceptionDetails"):
            print("JS exception:", r["exceptionDetails"].get("exception", {}).get("description", r["exceptionDetails"])[:300])
        return r.get("result", {}).get("value")


def launch():
    prof = tempfile.mkdtemp(prefix="edgeprof_")
    p = subprocess.Popen([EDGE, "--headless=new", f"--remote-debugging-port={PORT}", f"--user-data-dir={prof}",
                          "--hide-scrollbars", "--force-device-scale-factor=1", f"--window-size={W},{H}",
                          "--no-first-run", "--no-default-browser-check", "--allow-file-access-from-files", "about:blank"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    return p, prof


async def open_tab(url):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/json/new?about:blank", method="PUT")
    info = json.load(urllib.request.urlopen(req, timeout=10))
    ws = await websockets.connect(info["webSocketDebuggerUrl"], max_size=None)
    tab = Tab(ws)
    asyncio.ensure_future(tab.pump())
    await tab.send("Page.enable")
    await tab.send("Runtime.enable")
    await tab.send("Emulation.setDeviceMetricsOverride", width=round(W / SCALE), height=round(H / SCALE), deviceScaleFactor=SCALE, mobile=False)
    await tab.send("Page.navigate", url=url)
    await asyncio.sleep(2.0)
    await tab.js(HELPERS)
    return tab


async def run_steps(tab, steps):
    for s in steps:
        kind = s[0]
        if kind == "wait":
            await asyncio.sleep(s[1])
        elif kind == "js":
            await tab.js(s[1])
        elif kind == "cursor":
            await tab.js(CURSOR)
        elif kind == "move":   # ("move", selector, text, nth, seconds)
            sel, text, nth, dur = (list(s[1:]) + [None, 0, 0.9])[:4]
            ok = await tab.js(f"(() => {{ const e = __find({json.dumps(sel)}, {json.dumps(text)}, {nth or 0}); "
                              f"if (!e) return false; __moveTo(e, {dur}); return true; }})()")
            if not ok:
                print("  move: not found", sel, text, nth)
            await asyncio.sleep(dur + 0.15)
        elif kind == "click":  # ("click", selector, text, nth)
            sel, text, nth = (list(s[1:]) + [None, 0])[:3]
            ok = await tab.js(f"(() => {{ const e = __find({json.dumps(sel)}, {json.dumps(text)}, {nth or 0}); "
                              f"if (!e) return false; __moveTo(e, 0.9); return true; }})()")
            if not ok:
                print("  click: not found", sel, text, nth)
                continue
            await asyncio.sleep(1.05)
            await tab.js(f"(() => {{ __ripple(); const e = __find({json.dumps(sel)}, {json.dumps(text)}, {nth or 0}); "
                         "e && e.click(); })()")
        elif kind == "hover":  # dispatch mouse events so tooltips open
            sel, text, nth = (list(s[1:]) + [None, 0])[:3]
            b = await tab.js(f"(() => {{ const e = __find({json.dumps(sel)}, {json.dumps(text)}, {nth or 0}); "
                             "if (!e) return null; __moveTo(e, 0.9); const r = e.getBoundingClientRect(); "
                             "return [r.left + Math.min(r.width/2, 60), r.top + r.height/2]; })()")
            if not b:
                print("  hover: not found", sel, text, nth)
                continue
            await asyncio.sleep(1.0)
            await tab.send("Input.dispatchMouseEvent", type="mouseMoved", x=b[0], y=b[1])
        elif kind == "scroll":  # ("scroll", selector, text, nth, offset, ms)
            sel, text, nth, off, ms = (list(s[1:]) + [None, 0, 120, 1400])[:5]
            await tab.js(f"(async () => {{ const e = __find({json.dumps(sel)}, {json.dumps(text)}, {nth or 0}); "
                         f"if (!e) {{ console.log('nf'); return; }} const y = e.getBoundingClientRect().top + scrollY - {off}; "
                         f"await __smooth(y, {ms}); }})()")
        elif kind == "scrollby":
            await tab.js(f"__smooth(scrollY + {s[1]}, {s[2] if len(s) > 2 else 1200})")
        elif kind == "key":
            await tab.send("Input.dispatchKeyEvent", type="keyDown", key=s[1], code=s[1], windowsVirtualKeyCode=27 if s[1] == "Escape" else 0)
            await tab.send("Input.dispatchKeyEvent", type="keyUp", key=s[1], code=s[1])


def encode(frames, t_end, out, fps=30):
    """Screencast frames (timestamp, jpeg b64) -> constant-fps mp4 (each frame held until the next)."""
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="frames_"))
    lines = []
    for i, (ts, data) in enumerate(frames):
        f = tmp / f"f{i:05d}.jpg"
        f.write_bytes(base64.b64decode(data))
        nxt = frames[i + 1][0] if i + 1 < len(frames) else t_end
        lines.append(f"file '{f.as_posix()}'\nduration {max(0.001, nxt - ts):.4f}")
    lines.append(f"file '{(tmp / f'f{len(frames) - 1:05d}.jpg').as_posix()}'")
    (tmp / "list.txt").write_text("\n".join(lines), encoding="utf-8")
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(tmp / "list.txt"),
                    "-vf", f"fps={fps},scale={W}:{H}:flags=lanczos,format=yuv420p", "-c:v", "libx264", "-crf", "16",
                    "-preset", "medium", str(out)], check=True)
    shutil.rmtree(tmp, ignore_errors=True)


async def record(url, pre, steps, out, lead=0.0):
    tab = await open_tab(url)
    await run_steps(tab, pre)
    await tab.js(CURSOR) if any(s[0] in ("click", "move", "hover") for s in steps) else None
    await tab.send("Page.startScreencast", format="jpeg", quality=92, maxWidth=W, maxHeight=H, everyNthFrame=1)
    await asyncio.sleep(0.3)
    tab.recording = True
    t0 = time.time()
    # a frame at the very start, even if nothing moves
    await tab.js("document.body.style.outline = '0px solid transparent'")
    await asyncio.sleep(lead)
    await run_steps(tab, steps)
    tab.recording = False
    t_end = time.time()
    await tab.send("Page.stopScreencast")
    frames = tab.frames
    if not frames:
        raise SystemExit("no frames")
    # screencast timestamps are seconds (wall clock); keep them relative to the first frame
    base = frames[0][0]
    rel = [(ts - base, d) for ts, d in frames]
    dur = t_end - t0
    encode(rel, dur, out)
    print(f"{out.name}: {len(frames)} frames, {dur:.1f}s")
    await tab.ws.close()


async def probe(url, expr, pre=()):
    tab = await open_tab(url)
    await run_steps(tab, list(pre))
    print(json.dumps(await tab.js(expr), indent=1, ensure_ascii=False)[:6000])
    await tab.ws.close()


def main():
    proc, prof = launch()
    try:
        if sys.argv[1] == "probe":
            pre = json.loads(sys.argv[4]) if len(sys.argv) > 4 else []
            asyncio.run(probe(sys.argv[2], sys.argv[3], pre))
        elif sys.argv[1] == "scene":
            sys.path.insert(0, str(HERE))
            import scenes
            (HERE / "clips").mkdir(exist_ok=True)
            for name in sys.argv[2:]:
                sc = scenes.SCENES[name]
                asyncio.run(record(sc["url"], sc.get("pre", []), sc["steps"], HERE / "clips" / f"{name}.mp4"))
        elif sys.argv[1] == "shot":  # a still: url, pre steps, out
            sys.path.insert(0, str(HERE))
            import scenes
            for name in sys.argv[2:]:
                sc = scenes.SCENES[name]
                asyncio.run(still(sc["url"], sc.get("pre", []) + sc["steps"], HERE / "shots" / f"{name}.png"))
    finally:
        proc.terminate()
        time.sleep(0.5)
        shutil.rmtree(prof, ignore_errors=True)


async def still(url, steps, out):
    tab = await open_tab(url)
    await run_steps(tab, steps)
    r = await tab.send("Page.captureScreenshot", format="png")
    out.write_bytes(base64.b64decode(r["data"]))
    print(out.name)
    await tab.ws.close()


if __name__ == "__main__":
    main()
