#!/usr/bin/env python
"""Review every paper in a collection and write one dossier per paper plus a collection summary.

    python run_review.py --collection path/to/collection --out outputs

Provider/model: --provider anthropic (default, needs ANTHROPIC_API_KEY; model claude-haiku-5-5),
--provider openai (needs OPENAI_API_KEY; model gpt-6-luna), --provider gemini (needs GEMINI_API_KEY; model
gemini-3.5-flash) or --provider local (a model served by Ollama on this machine, no key; for offline testing -
much slower and weaker). With only one key set, that provider is used.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from reviewer.collection import summarise_collection
from reviewer.ingest import discover_papers
from reviewer.llm import Usage
from reviewer.pipeline import refinalize_dossier, review_paper, write_fallback_dossier
from reviewer.render import render_collection

DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "openai": "gpt-6-luna", "gemini": "gemini-3.5-flash",
                  "local": "qwen3.5:4b"}
LOCAL_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")  # Ollama speaks the Messages API
_print_lock = threading.Lock()


def _default_provider() -> str:
    """Anthropic (Claude Haiku) is the benchmarked default; Gemini is used when only a Gemini key is set."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
        return "gemini"
    return "anthropic"


def preflight(folders) -> int:
    """Offline check of a collection: what the reviewer can read in each paper folder. Returns an exit code."""
    from reviewer.checks import run_text_checks
    from reviewer.ingest import load_paper
    bad = 0
    t0 = time.time()
    for f in folders:
        if not _has_files(f):
            bad += 1
            log(f"[{f.name}] EMPTY: the folder holds no files (it will get a dossier saying so)")
            continue
        try:
            b = load_paper(f)
        except Exception as e:
            bad += 1
            log(f"[{f.name}] CANNOT READ: {type(e).__name__}: {e}")
            continue
        pdfs = b.all_pdfs()
        pages = sum(len(d.pages) for d in pdfs)
        chars = sum(len(p) for d in pdfs for p in d.pages)
        kinds: dict = {}
        for x in b.data_files:
            kinds[x.kind] = kinds.get(x.kind, 0) + 1
        warn = []
        if b.unreadable:
            warn.append(f"PDF(s) that cannot be opened: {'; '.join(b.unreadable)}")
        if not b.main_pdf:
            warn.append(f"no readable PDF: the paper's text is taken from {b.main_text}" if b.main_text else
                        "no readable PDF and no text document: only the data and code files can be reviewed")
        elif pages and chars / pages < 300:
            warn.append(f"very little text per page ({chars // max(pages, 1)} chars): scanned PDF? citations will be hard to verify")
        unparsed = [x.rel_path for x in b.data_files if x.kind == "other" and not x.rel_path.lower().endswith(".zip")]
        if unparsed:
            warn.append(f"not parsed (still available to the sandbox): {', '.join(unparsed[:5])}")
        hits = run_text_checks(b)
        log(f"[{b.paper_id}] main={b.main_pdf.rel_path if b.main_pdf else '-'} | {len(pdfs)} PDF(s), {pages} pages, "
            f"{chars:,} chars | files {kinds or 'none'} | numeric-check flags {len(hits)}"
            + (f" | WARNING: {'; '.join(warn)}" if warn else ""))
        bad += bool(not b.main_pdf and not b.main_text)
    log(f"Checked {len(folders)} paper folder(s) in {time.time() - t0:.1f} s: {'OK' if not bad else f'{bad} problem(s)'}")
    return 1 if bad else 0


def check_access(models) -> str | None:
    """Free start-up check that the key and model(s) work, so that a wrong key or model name stops the run with a
    clear message instead of producing fallback dossiers. Token counting costs nothing and sends no paper data.
    Only definite answers (bad key, no access, no credit, unknown model) stop the run; anything else (network,
    overload) is left to the run's own retries."""
    import anthropic
    client = anthropic.Anthropic(max_retries=1, timeout=30)
    for m in dict.fromkeys(m for m in models if m and m.startswith("claude")):
        try:
            client.messages.count_tokens(model=m, messages=[{"role": "user", "content": "ping"}])
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.PaymentRequiredError,
                anthropic.NotFoundError) as e:
            return f"{m}: {type(e).__name__} ({e.status_code}): {getattr(e, 'message', e)}"
        except Exception:
            return None
    return None


def _has_files(folder: Path) -> bool:
    return any(p.is_file() for p in Path(folder).rglob("*"))


def log(msg: str):
    with _print_lock:
        print(time.strftime("%H:%M:%S"), msg, flush=True)


PRESETS = {
    # all three Claude models: Haiku does the heavy lifting (extraction, reproduction agent, numeric error hunt),
    # Sonnet reads for wording problems, Opus is the second referee and writes the collection summary
    "max": {"hunt_model": "numbers=claude-haiku-5-5,wording=claude-sonnet-5-5", "verify_model": "claude-opus-5-5",
            "collection_model": "claude-opus-5-5"},
}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    io = ap.add_argument_group("input / output")
    io.add_argument("--collection", required=True,
                    help="folder with one sub-folder per paper, or a single paper folder (with its PDF at the top level)")
    io.add_argument("--out", default="outputs", help="output folder")
    io.add_argument("--papers", nargs="*", help="only these paper folder names (default: all)")
    io.add_argument("--resume", action="store_true",
                    help="re-use dossiers already in --out (no model calls for them); review only the missing or failed ones")
    io.add_argument("--lang", choices=["en", "es"], default=os.environ.get("REVIEW_LANG") or "en",
                    help="language the reviews are written in (default en); quotes stay verbatim, in the paper's language")
    io.add_argument("--check", action="store_true",
                    help="no API key needed: read every paper and data file, run the numeric checks, report problems, exit")
    io.add_argument("--audit", action="store_true",
                    help="no API key and no model calls: re-check every citation of the finished run in --out against the "
                         "files in --collection (word for word, on the cited page) and the input files against the "
                         "run's SHA-256 fingerprints; writes citation_recheck.json")
    io.add_argument("--replay", metavar="RUN_FOLDER",
                    help="no API key and no cost: run the whole review again from the model replies recorded in "
                         "RUN_FOLDER/model_responses.json.gz (written by every run), with that run's settings. Files, "
                         "Python re-analyses, citation checks and rules run for real; the dossiers come out the same")

    m = ap.add_argument_group("models")
    m.add_argument("--provider", choices=["anthropic", "openai", "gemini", "local"], default=os.environ.get("REVIEW_PROVIDER") or _default_provider(),
                   help="default: anthropic if ANTHROPIC_API_KEY is set, else openai if OPENAI_API_KEY is set, else "
                        "gemini if GEMINI_API_KEY (or GOOGLE_API_KEY) is set. 'local': an Ollama model at $OLLAMA_URL (default http://localhost:11434), no key; "
                        "give it a context of at least 32k tokens (OLLAMA_CONTEXT_LENGTH=32768 on the server)")
    m.add_argument("--model", default=os.environ.get("REVIEW_MODEL"), help="main model (default: claude-haiku-5-5; openai: gpt-6-luna; gemini: gemini-3.5-flash)")
    m.add_argument("--preset", choices=sorted(PRESETS), help="'max': Haiku + Sonnet (wording hunt) + Opus (second "
                   "referee, collection summary); about 5x the cost of the default")
    m.add_argument("--hunt-model", default="same",
                   help="model of the independent error hunt: 'same' (default) = --model, 'off' = disabled, "
                        "'numbers=MODEL,wording=MODEL' = a model per hunt call")
    m.add_argument("--verify-model", default=None, help="model of the second-referee check (default: --model)")
    m.add_argument("--collection-model", default=None, help="model of the collection summary (default: --model)")
    m.add_argument("--fallbacks", nargs="*", default=None,
                   help="fallback models when a model is unavailable (default: built-in; no names = disabled)")

    e = ap.add_argument_group("thinking effort (low | medium | high)")
    e.add_argument("--effort", default="medium", help="final review answer")
    e.add_argument("--step-effort", default="low", help="intermediate tool steps (writing the next script)")
    e.add_argument("--extract-effort", default="low", help="claim extraction")
    e.add_argument("--hunt-effort", default="medium", help="error hunt")
    e.add_argument("--collection-effort", default="low", help="collection summary")

    lim = ap.add_argument_group("limits")
    lim.add_argument("--workers", type=int, default=int(os.environ.get("REVIEW_WORKERS", 0)),
                     help="papers reviewed in parallel (default: all papers, at most 8)")
    lim.add_argument("--max-steps", type=int, default=8, help="max python executions per paper")
    lim.add_argument("--step-timeout", type=int, default=180, help="seconds per python execution")
    lim.add_argument("--hunt-items", type=int, default=8, help="max problems per error-hunt call")
    lim.add_argument("--no-verify", action="store_true", help="skip the second-referee pass (one call per paper)")
    lim.add_argument("--fetch-cited", choices=["auto", "all", "off"], default=os.environ.get("REVIEW_FETCH_CITED") or "auto",
                     help="rule 5(a)(ii): download the data and code the paper itself cites (GitHub, GitLab, Bitbucket, "
                          "Zenodo, Figshare, OSF, GEO; size-capped) before reviewing it. auto (default): only for a paper "
                          "whose folder holds nothing but its PDF(s); all: every paper; off: never")
    lim.add_argument("--link-claims", action="store_true",
                     help="the second referee also ties each problem to the claims it bears on, so error-hunt findings "
                          "can change a claim's label (not yet benchmarked; off by default)")
    lim.add_argument("--price-in", type=float, help="$/M input tokens override (cost estimate)")
    lim.add_argument("--price-out", type=float, help="$/M output tokens override (cost estimate)")
    return ap


def stage_config(args, model: str) -> dict:
    """Per-paper settings for reviewer.pipeline.review_paper."""
    hunt = None if args.hunt_model == "off" else (model if args.hunt_model == "same" else args.hunt_model)
    return {"max_steps": args.max_steps, "step_timeout": args.step_timeout, "verify": not args.no_verify,
            "extract_effort": args.extract_effort, "hunt_model": hunt, "hunt_effort": args.hunt_effort,
            "hunt_items": args.hunt_items, "verify_model": args.verify_model, "link_claims": args.link_claims}


REPLAY_KEEP = {"collection", "out", "papers", "resume", "check", "audit", "replay", "workers"}


def main():
    args = build_parser().parse_args()
    from reviewer import recording
    if args.replay:
        rdir = Path(args.replay).resolve()
        if not (rdir / recording.FILE).is_file() or not (rdir / "run_report.json").is_file():
            sys.exit(f"--replay needs {recording.FILE} and run_report.json in {rdir} (written by every run since Dec 9)")
        settings = json.loads((rdir / "run_report.json").read_text(encoding="utf-8")).get("settings", {})
        for k, v in settings.items():
            if k not in REPLAY_KEEP and hasattr(args, k):
                setattr(args, k, v)
        if args.provider not in ("anthropic", "openai"):
            sys.exit("--replay works with runs recorded with Claude or GPT")
        recording.RECORDER = recording.Recorder("replay", rdir / recording.FILE)
        # the client objects want a key; no request ever leaves this machine in a replay
        os.environ.setdefault({"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}[args.provider], "replay-no-key")
    else:
        recording.RECORDER = recording.Recorder("record")
    for k, v in PRESETS.get(args.preset, {}).items():
        setattr(args, k, v)
    from reviewer import prompts
    prompts.set_language(args.lang)
    collection = Path(args.collection).resolve()
    out_root = Path(args.out).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    folders = [f for f in discover_papers(collection) if f != out_root]  # --out may lie inside the collection
    if args.papers:
        folders = [f for f in folders if f.name in set(args.papers)]
    if not folders:
        sys.exit(f"No paper folders found in {collection}")
    if args.check:
        sys.exit(preflight(folders))
    if args.audit:
        from reviewer.audit import audit_run
        sys.exit(0 if audit_run(collection, out_root, log)["ok"] else 1)
    model = args.model or DEFAULT_MODELS[args.provider]
    key_vars = {"gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "anthropic": ("ANTHROPIC_API_KEY",),
                "openai": ("OPENAI_API_KEY",), "local": ()}[args.provider]
    if key_vars and not any(os.environ.get(k) for k in key_vars):
        sys.exit(f"No API key: set {' or '.join(key_vars)} (provider {args.provider}, model {model}), e.g.\n"
                 f"    export {key_vars[0]}=...            (Windows PowerShell: $env:{key_vars[0]}=\"...\")\n"
                 f"To check that every paper and data file can be read without a key, add --check.")
    if args.provider == "anthropic" and not args.replay:
        hunt = [] if args.hunt_model in (None, "same", "off", "none") else [x.split("=")[-1] for x in args.hunt_model.split(",")]
        bad = check_access([model, args.verify_model, args.collection_model, *hunt])
        if bad:
            sys.exit(f"The API rejected the key or model, so no review was started: {bad}. "
                     "Check ANTHROPIC_API_KEY and --model.")
    if args.provider == "openai" and not args.replay:
        from reviewer.openai_llm import check_access as openai_access
        bad = openai_access([model, args.verify_model, args.collection_model])
        if bad:
            sys.exit(f"The API rejected the key or model, so no review was started: {bad}. "
                     "Check OPENAI_API_KEY and --model.")
    # one local GPU serves one paper at a time; the API serves all papers at once
    workers = args.workers if args.workers > 0 else (1 if args.provider == "local" else min(len(folders), 8))

    def make_llm(model_override=None, usage=None):
        """One client per paper/stage. model_override selects a stage-specific model (cascade); usage is shared so
        that every call of a paper is priced, by the model that served it, in one account."""
        m = model_override or model
        usage = usage or Usage()
        if args.provider == "gemini":
            from reviewer.gemini_llm import GEMINI_PRICES, Gemini
            price = None
            if args.price_in is not None and args.price_out is not None:
                price = (args.price_in, args.price_out, args.price_in / 10)
            return Gemini(model=m, effort=args.effort, step_effort=args.step_effort, usage=usage, log=log, price=price,
                          fallbacks=args.fallbacks)
        if args.provider == "openai":
            from reviewer.openai_llm import OpenAI
            price = None
            if args.price_in is not None and args.price_out is not None:
                price = (args.price_in, args.price_out, args.price_in / 10)
            return OpenAI(model=m, effort=args.effort, step_effort=args.step_effort, usage=usage, log=log, price=price)
        from reviewer.llm import Claude
        if args.provider == "local":
            return Claude(model=m, effort=args.effort, step_effort=args.step_effort, usage=usage, log=log,
                          use_fallbacks=False, base_url=LOCAL_URL, api_key="ollama", strict_output=False,
                          max_tokens=16000, timeout=3600)
        return Claude(model=m, effort=args.effort, step_effort=args.step_effort, usage=usage, log=log,
                      use_fallbacks=args.fallbacks is None or bool(args.fallbacks))

    cfg = stage_config(args, model)
    log(f"Reviewing {len(folders)} paper(s) from {collection} with {args.provider}:{model}, {workers} in parallel")
    t0 = time.time()
    dossiers = {}
    if args.resume:
        for f in folders:
            d = refinalize_dossier(f, out_root, log)
            if d is not None:
                dossiers[f.name] = d
    for f in folders:  # an empty folder still gets a (minimal) dossier; no model call
        if f.name not in dossiers and not _has_files(f):
            log(f"[{f.name}] the folder holds no files; writing a minimal dossier")
            dossiers[f.name] = write_fallback_dossier(f, out_root, "the paper folder contains no files to review")
    todo = [f for f in folders if f.name not in dossiers]
    fetched: dict = {}
    if args.fetch_cited != "off" and todo:
        from reviewer.resources import prepare_cited_collection
        todo, fetched = prepare_cited_collection(todo, out_root, args.fetch_cited, log)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(review_paper, f, out_root, make_llm, cfg, log): f for f in todo}
        for fut in as_completed(futs):
            f = futs[fut]
            try:
                dossiers[f.name] = fut.result()
            except Exception as e:  # review_paper already writes a fallback dossier; this is a last resort
                log(f"[{f.name}] fatal: {type(e).__name__}: {e}; writing a fallback dossier")
                dossiers[f.name] = write_fallback_dossier(f, out_root, f"{type(e).__name__}: {e}")
    ordered = [dossiers[f.name] for f in folders if f.name in dossiers]
    missing = [f.name for f in folders if f.name not in dossiers]
    if missing:
        log(f"WARNING: no dossier for {missing}")

    if fetched:  # the summary and the viewer read every paper from one folder: the mirror, completed with the others
        from reviewer.resources import _link_tree
        mirror = out_root / "_with_cited"
        for f in folders:
            if not (mirror / f.name).exists():
                _link_tree(f, mirror / f.name)
        collection = mirror
    log("Collection summary")
    cl = make_llm(args.collection_model)
    summary, overlaps, caudit = summarise_collection(ordered, collection, cl, log, effort=args.collection_effort)
    total_cost = sum(d.get("run", {}).get("usage", {}).get("cost_usd", 0) for d in ordered) + cl.usage.cost_usd
    models_used: dict = {}
    for u in [d.get("run", {}).get("models_used") or {} for d in ordered] + [getattr(cl, "models_used", {}) or {}]:
        for m, n in u.items():
            models_used[m] = models_used.get(m, 0) + n
    run = {"seconds": round(time.time() - t0, 1), "cost_usd": round(total_cost, 4), "papers": len(ordered),
           "model": f"{args.provider}:{model}", "models_used": models_used, "lang": args.lang,
           "paper_seconds_sum": round(sum(d.get("run", {}).get("seconds", 0) for d in ordered), 1),
           "reused_dossiers": sorted(set(dossiers) - {f.name for f in todo}), "fetched_cited": fetched}
    (out_root / "collection_summary.json").write_text(json.dumps({"summary": summary, "overlaps": overlaps, "run": run,
                                                                   "citation_audit": caudit}, indent=2, ensure_ascii=False), encoding="utf-8")
    (out_root / "collection_summary.md").write_text(render_collection(summary, ordered, overlaps, run), encoding="utf-8")
    from reviewer.audit import fingerprints
    report = {"run": run, "per_paper": {d["paper_id"]: d.get("run", {}) for d in ordered},
              "collection_usage": cl.usage.as_dict(), "settings": vars(args),
              "inputs": {f.name: fingerprints(f) for f in folders}}  # SHA-256 of every input file, for --audit
    if args.replay:
        rec = recording.RECORDER
        report["replay"] = {"from": str(Path(args.replay).resolve()), "replies_used": len(rec.used),
                            "replies_recorded": len(rec.replies), "matched": rec.hits}
        log(f"Replay: {len(rec.used)} of {len(rec.replies)} recorded replies used "
            f"({rec.hits['exact']} by exact request, {rec.hits['loose']} by paper, stage and position); no model was called")
    else:
        saved = recording.RECORDER.save(out_root, {"run": run, "settings": vars(args)})
        if saved:
            log(f"Model replies recorded in {saved.name}: `--replay {out_root}` repeats this run with no key and no cost")
    (out_root / "run_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    try:  # offline HTML viewer; never fails the run
        from reviewer.viewer import build_viewer
        build_viewer(out_root, collection, log)
    except Exception as e:
        log(f"viewer not built: {type(e).__name__}: {e}")
    log(f"Done: {len(ordered)} dossiers + collection summary in {out_root} | {run['seconds']} s | est. ${run['cost_usd']:.3f}"
        f" | open {out_root / 'index.html'}")


if __name__ == "__main__":
    main()
