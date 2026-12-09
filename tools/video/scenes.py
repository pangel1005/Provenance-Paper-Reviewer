"""Scenes of the Provenance video. Each: url, pre (steps before recording), steps (recorded)."""
import pathlib

HERE = pathlib.Path(__file__).parent
SITE = (HERE / "site" / "index.html").as_uri() + "?lang=en"
CARDS = (HERE / "cards").as_uri()
ST = "#03_Strittmatter_1993_APOE_Alzheimers"
NO_INTRO = ("js", "try{sessionStorage.setItem('introSeen','1')}catch(e){}; if (!INTRO.hidden) closeIntro();")
MAIN_TOP = ("js", "document.querySelector('#main').scrollTo(0,0)")


def mscroll(sel, text=None, nth=0, off=140, ms=1400):
    """Smooth scroll of the #main container to an element."""
    import json
    return ("js", "(async () => { const m = document.querySelector('#main'); const e = __find(%s, %s, %d); "
                  "if (!e) return; const y = e.getBoundingClientRect().top + m.scrollTop - %d; const y0 = m.scrollTop, "
                  "t0 = performance.now(); await new Promise(r => { const f = t => { const k = Math.min(1, (t - t0) / %d), "
                  "q = k < .5 ? 2*k*k : 1 - Math.pow(-2*k + 2, 2) / 2; m.scrollTo(0, y0 + (y - y0) * q); "
                  "k < 1 ? requestAnimationFrame(f) : r(); }; requestAnimationFrame(f); }); })()"
            % (json.dumps(sel), json.dumps(text), nth, off, ms))


SCENES = {
    # ---- stills to check framing
    "s_intro": {"url": SITE, "pre": [], "steps": [("wait", 7)]},
    "s_summary": {"url": SITE, "pre": [], "steps": [NO_INTRO, ("wait", 6)]},
    "s_stritt": {"url": SITE + ST, "pre": [], "steps": [NO_INTRO, ("wait", 6)]},
    "s_stritt_problems": {"url": SITE + ST, "pre": [], "steps": [NO_INTRO, ("wait", 3), ("click", "button.ptab", "Problems"),
                                                                  ("wait", 1.5), mscroll("button.ptab", "Problems", 0, 160), ("wait", 2)]},
}

SCENES["s_cite"] = {"url": SITE + ST, "pre": [], "steps": [NO_INTRO, ("wait", 2), ("click", "button.ptab", "Problems"), ("wait", 1.2),
                    mscroll("button.ptab", "Problems", 0, 120), ("wait", 1.5), ("click", ".cite"), ("wait", 3)]}

OPEN_Z = [("click", "button.ptab", "Problems"), ("wait", 1.0), mscroll("button.ptab", "Problems", 0, 90, 1300), ("wait", 1.6),
          ("click", "details.fold.acc summary", "2.44"), ("wait", 1.4)]
SCENES["s_pdf"] = {"url": SITE + ST, "pre": [NO_INTRO, ("wait", 2)], "steps": OPEN_Z + [("click", "details[open] .cite", "p. 2"), ("wait", 3.5)]}
SCENES["s_out"] = {"url": SITE + ST, "pre": [NO_INTRO, ("wait", 2)], "steps": OPEN_Z + [("click", "details[open] .cite", "step_01.out"), ("wait", 3.5)]}

CARD = (HERE / "cards" / "card.html").as_uri()
FINISH = ("js", "document.getAnimations().forEach(a => a.finish())")
for c in ("02", "06", "08", "09", "10"):
    SCENES[f"s_card{c}"] = {"url": f"{CARD}?c={c}", "pre": [], "steps": [("js", "go()"), ("wait", 1), FINISH, ("wait", 0.5)]}

# ---------------- recorded scenes (Spanish UI, real time)
ES = (HERE / "site" / "index.html").as_uri() + "?lang=es"
OPEN_Z_ES = [("click", "button.ptab", "Problemas"), ("wait", 1.0), mscroll("button.ptab", "Problemas", 0, 90, 1400), ("wait", 1.4),
             ("click", "details.fold.acc summary", "2.44"), ("wait", 1.6)]
SCENES["v01"] = {"url": ES, "pre": [NO_INTRO, ("wait", 2)], "steps": [("wait", 0.4), ("js", "openIntro()"), ("wait", 8), ("js", "(async () => { const m = INTRO, y0 = m.scrollTop, y = m.scrollHeight - m.clientHeight, t0 = performance.now(); await new Promise(r => { const f = t => { const k = Math.min(1, (t - t0) / 1800), q = k < .5 ? 2*k*k : 1 - Math.pow(-2*k + 2, 2) / 2; m.scrollTo(0, y0 + (y - y0) * q); k < 1 ? requestAnimationFrame(f) : r(); }; requestAnimationFrame(f); }); })()"), ("wait", 0.6), ("move", "button.igo", None, 0, 1.4), ("wait", 2.5)]}
SCENES["v03"] = {"url": ES, "pre": [("wait", 3), ("js", "(async () => { const m = INTRO, y0 = m.scrollTop, y = m.scrollHeight - m.clientHeight, t0 = performance.now(); await new Promise(r => { const f = t => { const k = Math.min(1, (t - t0) / 1800), q = k < .5 ? 2*k*k : 1 - Math.pow(-2*k + 2, 2) / 2; m.scrollTo(0, y0 + (y - y0) * q); k < 1 ? requestAnimationFrame(f) : r(); }; requestAnimationFrame(f); }); })()"), ("wait", 2)], "steps": [
    ("cursor",), ("wait", 0.6), ("click", "button.igo"), ("wait", 6.5),
    ("move", "#chart", None, 0, 1.2), ("wait", 4.5),
    mscroll("#chart", None, 0, 60, 2200), ("wait", 6)]}
SCENES["v04"] = {"url": ES + ST, "pre": [NO_INTRO, ("wait", 3)], "steps": [("cursor",), ("wait", 1.2)] + OPEN_Z_ES + [
    ("click", "details[open] .cite", "p. 2"), ("wait", 7)]}
SCENES["v05"] = {"url": ES + ST, "pre": [NO_INTRO, ("wait", 2)] + OPEN_Z_ES, "steps": [
    ("cursor",), ("wait", 1.5), ("move", "details[open] .al", None, 0, 1.2), ("wait", 4),
    ("click", "details[open] .cite", "step_01.out"), ("wait", 10)]}
SCENES["v07"] = {"url": ES + ST, "pre": [NO_INTRO, ("wait", 3)], "steps": [
    ("cursor",), ("wait", 0.8), ("click", "button.ptab", "Afirmaciones"), ("wait", 1.0),
    mscroll("button.ptab", "Afirmaciones", 0, 90, 1400), ("wait", 3),
    ("move", "details.fold.acc summary", "No evaluable", 0, 1.2), ("wait", 3.5),
    ("move", "details.fold.acc summary", "Contradicha", 0, 1.2), ("wait", 4)]}
for c, secs in (("02", 22), ("06", 22), ("08", 22), ("09", 12), ("10", 8)):
    SCENES[f"c{c}"] = {"url": f"{CARD}?c={c}", "pre": [], "steps": [("wait", 0.4), ("js", "go()"), ("wait", secs)]}
