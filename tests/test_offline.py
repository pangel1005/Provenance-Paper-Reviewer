import json
"""Offline tests (no API key, no competition data): citation verification and numeric checks.

Run:  python -m pytest -q tests   (or simply: python tests/test_offline.py)
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reviewer.checks import run_text_checks  # noqa: E402
from reviewer.ingest import DataFile, PaperBundle, PdfDoc, PdfLine  # noqa: E402
from reviewer.locate import CitationResolver, verify_citations  # noqa: E402

PAGE1 = ("Results\nWe enrolled 412 patients. The odds ratio was 2.60 (95% CI, 1.68 to 4.02).\n"
         "Deaths occurred in 25/204 (15.3%) treated patients.\nAnother HR 1.20 (95% CI, 1.30 to 1.90).")


def make_bundle(tmp: Path) -> PaperBundle:
    lines = [PdfLine(1, l, "Results") for l in PAGE1.splitlines()]
    doc = PdfDoc("paper.pdf", [PAGE1], lines, [{"label": "Table 1", "page": 1, "text": "Table 1. x"}])
    (tmp / "data").mkdir()
    (tmp / "data" / "t.csv").write_text("group,n,deaths\ntreated,204,25\nplacebo,206,41\n", encoding="utf-8")
    df = DataFile("data/t.csv", "table", "0" * 64, 40, "")
    return PaperBundle("P1", tmp, doc, [], [df], "")


def test_resolver_accepts_verbatim_and_rejects_fabricated():
    with tempfile.TemporaryDirectory() as d:
        b = make_bundle(Path(d))
        r = CitationResolver(b)
        ok = r.resolve({"source": "paper.pdf", "page": 7, "quote": "The odds ratio was 2.60 (95% CI, 1.68 to 4.02)"})
        assert ok.ok and ok.page == 1  # page corrected from the model's 7 to the real 1
        bad = r.resolve({"source": "paper.pdf", "page": 1, "quote": "the treatment cured every single patient in the trial"})
        assert not bad.ok
        cell = r.resolve({"source": "data/t.csv", "quote": "placebo 206 41"})
        assert cell.ok and "row 3" in cell.locator
        wrong = r.resolve({"source": "data/t.csv", "quote": "placebo 999 41"})
        assert not wrong.ok


def test_verify_citations_drops_only_bad():
    with tempfile.TemporaryDirectory() as d:
        b = make_bundle(Path(d))
        obj = {"x": {"citations": [{"source": "paper.pdf", "page": 1, "quote": "We enrolled 412 patients."},
                                   {"source": "paper.pdf", "page": 1, "quote": "We enrolled 999 patients."}]}}
        audit = []
        kept = verify_citations(obj, CitationResolver(b), audit)
        assert kept == 1 and len(obj["x"]["citations"]) == 1 and len(audit) == 2


def test_numeric_checks_flag_planted_errors():
    with tempfile.TemporaryDirectory() as d:
        b = make_bundle(Path(d))
        hits = run_text_checks(b)
        kinds = {h["check"] for h in hits}
        assert "percent" in kinds      # 25/204 is 12.3%, not 15.3%
        assert "ratio_ci" in kinds     # 1.20 outside 1.30-1.90
        assert all(h["citation"]["page"] == 1 for h in hits)


def test_recommendation_cannot_contradict_findings():
    from reviewer.pipeline import calibrate_recommendation
    claims = [{"id": "C1", "importance": "primary"}, {"id": "C2", "importance": "secondary"}]
    review = {"evidence_check": [{"claim_id": "C1", "verdict": "Not supported"},
                                 {"claim_id": "C2", "verdict": "Cannot be assessed"}],
              "documented_problems": [], "data_code_check": {"failed": []},
              "recommendation": {"decision": "Accept", "confidence": "High", "rationale": ""}}
    notes = []
    calibrate_recommendation(claims, review, notes)
    assert review["recommendation"]["decision"] == "Major revision"
    assert review["recommendation"]["confidence"] == "Medium" and len(notes) == 2
    calibrate_recommendation(claims, review, notes)  # idempotent
    assert len(notes) == 2


def test_verifier_drops_and_regrades():
    from reviewer.pipeline import verify_problems

    class FakeLLM:
        def structured(self, system, blocks, schema, stage, effort=None):
            assert "#0" in blocks[0]["text"] and "#1" in blocks[0]["text"]
            return {"items": [{"index": 0, "verdict": "confirmed", "severity": "major", "reason": "abstract vs table"},
                              {"index": 1, "verdict": "not_shown", "severity": "minor", "reason": "different subgroup"}]}, None

    cite = [{"source": "paper.pdf", "page": 1, "locator": "", "quote": "x"}]
    review = {"documented_problems": [{"problem": "0.681 vs 0.581", "severity": "minor", "citations": cite},
                                      {"problem": "n differs", "severity": "major", "citations": cite}]}
    notes = []
    verify_problems(FakeLLM(), "P1", review, notes, log=lambda *a: None)
    assert [p["severity"] for p in review["documented_problems"]] == ["major"] and len(notes) == 2


def test_malformed_json_gets_one_repair_turn():
    from types import SimpleNamespace

    from reviewer.llm import Claude
    replies = iter(['{"a": 1 "b": 2}', '{"a": 1, "b": 2}'])

    def fake_request(system, messages, schema, stage, tools=None, tool_choice=None, effort=None):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=next(replies))], stop_reason="end_turn")

    c = Claude.__new__(Claude)
    c.log = lambda *a: None
    c._request = fake_request
    out, convo = c.structured("sys", [{"type": "text", "text": "x"}], {"type": "object"}, "test")
    assert out == {"a": 1, "b": 2} and len(convo) == 4  # user, bad answer, repair request, fixed answer


def test_patch_repair_adds_only_verified_citations():
    from types import SimpleNamespace

    from reviewer.pipeline import _verify_with_repair

    class FakeResolver:
        b = SimpleNamespace(paper_id="P1")

        def resolve(self, c):
            ok = "good" in c.get("quote", "")
            return SimpleNamespace(ok=ok, status="exact" if ok else "not_found", source=c.get("source"),
                                   page=c.get("page"), section="", locator="")

    class FakeLLM:
        def continue_structured(self, system, convo, text, schema, stage, tools=None, effort=None):
            assert "documented_problems[1]" in text and "evidence_check[0].evidence[0]" in text
            return {"fixes": [{"where": "documented_problems[1]", "citations": [
                                   {"source": "paper.pdf", "page": 2, "locator": "", "quote": "a good quote"}]},
                              {"where": "evidence_check[0].evidence[0]", "citations": [
                                   {"source": "paper.pdf", "page": 3, "locator": "", "quote": "still wrong"}]},
                              {"where": "nonexistent[7]", "citations": []}]}, convo

    c = lambda q: {"source": "paper.pdf", "page": 1, "locator": "", "quote": q}  # noqa: E731
    data = {"documented_problems": [{"problem": "x", "citations": [c("good one")]},
                                    {"problem": "y", "citations": [c("fabricated")]}],
            "evidence_check": [{"claim_id": "C1", "evidence": [{"finding": "z", "citations": []}]}]}
    audit = []
    out, _ = _verify_with_repair(FakeLLM(), data, [], FakeResolver(), {}, "review", "sys", audit)
    assert [len(p["citations"]) for p in out["documented_problems"]] == [1, 1]
    assert out["documented_problems"][1]["citations"][0]["quote"] == "a good quote"
    assert out["evidence_check"][0]["evidence"][0]["citations"] == []


def test_lenient_json_repairs_unescaped_quotes():
    from reviewer.llm import Claude
    bad = 'Here: {"problem": "text says "liver" (33%)", "quote": "a\%b", "n": [1, 2]}'
    assert Claude._parse_json(bad) == {"problem": 'text says "liver" (33%)', "quote": "a\%b", "n": [1, 2]}


def test_tolerant_json_reads_what_the_local_repairs_cannot():
    from types import SimpleNamespace

    from reviewer.llm import Claude
    bad = '{"quote": "He said "yes", then left", "n": 1}'
    try:
        Claude._parse_json(bad)
        raise AssertionError("the local repairs alone should not read this")
    except json.JSONDecodeError:
        pass
    assert Claude._parse_json(bad, tolerant=True) == {"quote": 'He said "yes", then left', "n": 1}
    worse = '{"a": "x" "b": ["p "q", r", "s"], "t": "line1\nline2 \\% ok", "c": true,}'
    assert Claude._parse_json(worse, tolerant=True) == {"a": "x", "b": ['p "q", r', "s"], "t": "line1\nline2 \\% ok",
                                                         "c": True}
    # the corrected copy is as broken as the first reply: it is read tolerantly instead of failing the whole paper
    replies = iter([bad, '{"quote": "He said "no", then", "n": 2}'])

    def fake_request(system, messages, schema, stage, tools=None, tool_choice=None, effort=None):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=next(replies))], stop_reason="end_turn")

    c = Claude.__new__(Claude)
    c.log = lambda *a: None
    c._request = fake_request
    out, _ = c.structured("sys", [{"type": "text", "text": "x"}], {"type": "object"}, "test")
    assert out == {"quote": 'He said "no", then', "n": 2}


def test_schema_echo_gets_a_corrected_copy_and_small_issues_are_conformed():
    from types import SimpleNamespace

    from reviewer import schemas
    from reviewer.llm import Claude
    from reviewer.render import render_dossier
    echo = json.dumps({"type": "object", "properties": {}, "evidence_check": [], "recommendation": {}})
    good = {"evidence_check": [{"claim_id": "C1", "verdict": "Supported", "confidence": "High", "rationale": "r",
                                "evidence": [{"source": "paper.pdf", "page": 1, "quote": "q", "citations": []}]}],
            "data_code_check": {"verified": [], "failed": [], "not_run": []}, "documented_problems": [],
            "missing_information": [], "questions_for_authors": [],
            "recommendation": {"decision": "Minor revision", "confidence": "Medium", "rationale": "r"}}
    replies = iter([echo, json.dumps(good)])

    def fake_request(system, messages, schema, stage, tools=None, tool_choice=None, effort=None):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=next(replies))], stop_reason="end_turn")

    c = Claude.__new__(Claude)
    c.log = lambda *a: None
    c._request = fake_request
    out, convo = c.structured("sys", [{"type": "text", "text": "x"}], schemas.REVIEW, "review")
    assert len(convo) == 4 and out["recommendation"]["decision"] == "Minor revision"
    ev = out["evidence_check"][0]["evidence"][0]  # an evidence item shaped like a citation: conformed, not crashed
    assert ev["finding"] == "" and "source" not in ev
    render_dossier({"paper_id": "P1", "summary": "", "claims": [], "review": out})


def test_concurrent_grammar_too_large_falls_back_instead_of_failing():
    """Two threads send the same large schema strictly; the second 400 arrives after the first thread already
    switched the schema to prompt-specified JSON. It must retry, not fail the paper."""
    from types import SimpleNamespace

    import anthropic
    import httpx2 as httpx

    from reviewer.llm import Claude, Usage
    schema = {"type": "object", "properties": {"z_race_test": {"type": "string"}}}
    sent = []

    class Stream:
        def __init__(self, kw):
            self.kw = kw

        def __enter__(self):
            sent.append("format" in self.kw["output_config"])
            if "format" in self.kw["output_config"]:
                Claude._loose_schemas.add(json.dumps(schema, sort_keys=True))  # the other thread got there first
                raise anthropic.BadRequestError("The compiled grammar is too large", body=None, response=httpx.Response(
                    400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")))
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return SimpleNamespace(content=[SimpleNamespace(type="text", text='{"z_race_test": "ok"}')],
                                   stop_reason="end_turn", model="m", usage=SimpleNamespace())

    c = Claude.__new__(Claude)
    c.model, c.effort, c.max_tokens, c.use_fallbacks = "m", "low", 1000, False
    c.log, c.models_used, c.usage = (lambda *a: None), {}, Usage()
    c.client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: Stream(kw)))
    try:
        out, _ = c.structured("sys", [{"type": "text", "text": "x"}], schema, "test")
    finally:
        Claude._loose_schemas.discard(json.dumps(schema, sort_keys=True))
    assert out == {"z_race_test": "ok"} and sent == [True, False]


def test_compact_api_schema_expands_to_the_same_schema():
    """The $defs form sent to the API (small enough for constrained decoding) must mean exactly the same schema."""
    from reviewer import schemas

    def expand(x, defs):
        if isinstance(x, dict):
            if "$ref" in x:
                return expand(defs[x["$ref"].split("/")[-1]], defs)
            return {k: expand(v, defs) for k, v in x.items() if k != "$defs"}
        if isinstance(x, list):
            return [expand(v, defs) for v in x]
        return x

    for name in ("REVIEW", "HUNT", "EXTRACT", "VERIFY", "VERIFY_LINKED", "REPAIR_PATCH", "COLLECTION"):
        full = getattr(schemas, name)
        api = schemas.for_api(full)
        assert expand(api, api.get("$defs", {})) == full, name
    assert len(json.dumps(schemas.for_api(schemas.REVIEW))) < len(json.dumps(schemas.REVIEW)) / 2


def test_agent_tool_phase_then_strict_final_answer():
    """Tool steps run with no output format; the claims arrive in the first tool result; after DONE the final JSON
    is requested once with the schema and no tool choice."""
    from types import SimpleNamespace

    from reviewer.llm import Claude
    B = lambda **kw: SimpleNamespace(**kw)  # noqa: E731
    replies = iter([
        B(content=[B(type="thinking", thinking="t"), B(type="tool_use", id="u1", input={"code": "print(1)", "purpose": "p"})],
          stop_reason="tool_use"),
        B(content=[B(type="thinking", thinking="t"), B(type="text", text="DONE")], stop_reason="end_turn"),
        B(content=[B(type="text", text='{"ok": true}')], stop_reason="end_turn"),
    ])
    calls = []

    def fake_request(system, messages, schema, stage, tools=None, tool_choice=None, effort=None):
        calls.append({"schema": schema, "choice": tool_choice, "messages": messages})
        return next(replies)

    class SB:
        paper_id = "P1"

        def run(self, code, purpose):
            return {"file": "repro/step_01.py", "ok": True, "output": "1", "line_offset": 0, "output_file": "x"}

    c = Claude.__new__(Claude)
    c.log, c._request, c.effort, c.step_effort = (lambda *a: None), fake_request, "medium", "low"
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    out, _ = c.agent("sys", [{"type": "text", "text": "task"}], schema, SB(), "review", max_steps=4,
                     late_context=lambda: "CLAIMS C1 C2")
    assert out == {"ok": True}
    assert [x["schema"] is None for x in calls] == [True, True, False]
    assert calls[2]["choice"] == {"type": "none"} and calls[0]["choice"] == {"type": "auto"}
    tool_result_msg = calls[1]["messages"][2]["content"]
    assert any(b.get("text") == "CLAIMS C1 C2" for b in tool_result_msg if isinstance(b, dict))
    from reviewer.llm import FINAL_ANSWER_NOTE  # the final request follows the DONE turn
    assert any(m["role"] == "user" and m["content"] == FINAL_ANSWER_NOTE for m in calls[2]["messages"])


def test_rubric_labels_map_partial_by_what_contradicts_the_claim():
    """Rubric labels: Partially supported becomes Contradicted only on direct contradiction (contradicting evidence,
    failed reproduction, critical problem); a major side problem leaves it Verified with the caveat."""
    from reviewer.pipeline import assign_rubric_labels
    from reviewer.render import render_dossier
    ev = lambda cid, v, eff="supports": {"claim_id": cid, "verdict": v, "confidence": "Medium", "rationale": "r",  # noqa: E731
                                         "evidence": [{"finding": "f", "effect": eff, "citations": []}]}
    review = {"evidence_check": [ev("C1", "Supported"), ev("C2", "Not supported"), ev("C3", "Cannot be assessed"),
                                 ev("C4", "Partially supported", "contradicts"), ev("C5", "Partially supported"),
                                 ev("C6", "Partially supported"), ev("C7", "Partially supported"),
                                 ev("C8", "Partially supported")],
              "documented_problems": [{"severity": "major", "claim_ids": ["C5"], "problem": "p"},
                                      {"severity": "critical", "claim_ids": ["C6"], "problem": "p"}],
              "data_code_check": {"failed": [  # only a real recomputation (a repro output) counts against a claim
                  {"claim_ids": ["C7"], "description": "d", "citations": [{"source": "repro/step_01.out.txt", "quote": "q"}]},
                  {"claim_ids": ["C8"], "description": "text-only comparison", "citations": [{"source": "paper.pdf", "quote": "q"}]}]}}
    got = {e["claim_id"]: e["label"] for e in assign_rubric_labels(review)["evidence_check"]}
    assert got == {"C1": "Verified", "C2": "Contradicted", "C3": "Cannot be assessed", "C4": "Contradicted",
                   "C5": "Verified", "C6": "Contradicted", "C7": "Contradicted", "C8": "Verified"}, got
    md = render_dossier({"paper_id": "P", "claims": [], "review": review})
    assert "| C4 | **Contradicted (detail: Partially supported)** |" in md and "| C1 | **Verified** |" in md

def test_second_hunt_waits_for_the_first_to_warm_the_cache():
    """Both hunts share the paper prefix: the second starts only after the first has begun responding."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace

    from reviewer.pipeline import _start_hunts
    order, lock = [], threading.Lock()

    class FakeLLM:
        model, supports_started_signal = "m", True

        def structured(self, system, blocks, schema, stage, effort=None, started=None):
            with lock:
                order.append(("start", stage))
            if started is not None:
                time.sleep(0.2)
                started.set()
            time.sleep(0.1)
            return {"problems": []}, []

    fake = FakeLLM()
    p = SimpleNamespace(bundle=SimpleNamespace(paper_id="P"), bundle_block={"type": "text", "text": "paper"}, leads_txt="")
    with ThreadPoolExecutor(4) as pool:
        futs = _start_hunts(p, {"hunt_model": "same"}, lambda m: fake, "m", pool)
        [f.result() for f in futs]
    assert [x[1] for x in order] == ["hunt_numbers", "hunt_wording"], order

def test_xlsx_cache_reads_are_identical_to_pandas():
    """A sheet read through the cache (cold and warm) equals pandas' own read, for several read options."""
    import tempfile

    import openpyxl
    import pandas as pd
    from pandas.io.excel._openpyxl import OpenpyxlReader

    from reviewer import xlsx_cache
    d = tempfile.mkdtemp()
    f = str(Path(d) / "t.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "A"
    for row in (["title"], [], ["gene", "p", "FC", None, "flag"], ["X1", 0.001, -1.5, None, True], ["X2", 2, 3.0],
                [None, None, None], ["X3", "=1/0", 7]):
        ws.append(row)
    wb.create_sheet("B").append([1, 2, 3])
    wb.save(f)
    variants = [dict(header=None), dict(header=None, dtype=str), dict(skiprows=2), dict(header=None, nrows=2),
                dict(skiprows=2, nrows=2, usecols=[0, 2])]
    original = OpenpyxlReader.get_sheet_data
    try:
        expected = [pd.read_excel(f, sheet_name=None, **v) for v in variants]
        assert xlsx_cache.install(str(Path(d) / "cache"))
        for _ in ("cold", "warm"):
            for v, exp in zip(variants, expected):
                got = pd.read_excel(f, sheet_name=None, **v)
                assert list(got) == list(exp)
                for k in exp:
                    pd.testing.assert_frame_equal(got[k], exp[k])
        assert list((Path(d) / "cache").glob("*.pkl")), "nothing was cached"
    finally:
        OpenpyxlReader.get_sheet_data = original

def test_major_revision_needs_strong_evidence():
    """Major revision stays only with a critical problem, a contradicted primary claim or a failed reproduction of a
    primary claim; otherwise it is lowered to Minor revision (and a second calibration changes nothing)."""
    import copy

    from reviewer.pipeline import calibrate_recommendation
    claims = [{"id": "C1", "importance": "primary"}, {"id": "C2", "importance": "secondary"}]
    ev = lambda v, eff="supports": [{"claim_id": "C1", "verdict": v, "confidence": "Medium", "rationale": "",  # noqa: E731
                                     "evidence": [{"effect": eff}]},
                                    {"claim_id": "C2", "verdict": "Not supported", "confidence": "Medium",
                                     "rationale": "", "evidence": []}]
    base = {"recommendation": {"decision": "Major revision", "confidence": "Medium", "rationale": "r"},
            "documented_problems": [{"severity": "major", "claim_ids": ["C1"], "problem": "p"}],
            "data_code_check": {"failed": []}}
    weak = calibrate_recommendation(claims, {**copy.deepcopy(base), "evidence_check": ev("Partially supported")}, [])
    assert weak["recommendation"]["decision"] == "Minor revision"  # only a secondary claim is contradicted
    again = calibrate_recommendation(claims, copy.deepcopy(weak), [])
    assert again["recommendation"]["decision"] == "Minor revision"
    strong = calibrate_recommendation(
        claims, {**copy.deepcopy(base), "evidence_check": ev("Partially supported", "contradicts")}, [])
    assert strong["recommendation"]["decision"] == "Major revision"
    failed = copy.deepcopy(base)
    failed["data_code_check"]["failed"] = [{"claim_ids": ["C1"], "description": "d",
                                            "citations": [{"source": "repro/step_01.out.txt", "quote": "q"}]}]
    assert calibrate_recommendation(claims, copy.deepcopy({**failed, "evidence_check": ev("Supported")}), [])[
        "recommendation"]["decision"] == "Major revision"
    failed["data_code_check"]["failed"][0]["citations"] = [{"source": "paper.pdf", "quote": "q"}]  # no run of ours
    assert calibrate_recommendation(claims, {**failed, "evidence_check": ev("Supported")}, [])["recommendation"][
        "decision"] == "Minor revision"

def test_second_referee_can_tie_hunt_problems_to_claims():
    """--link-claims: a confirmed problem the referee says contradicts a claim turns that claim Contradicted; unknown
    claim ids are ignored; without claims the plain schema is used and nothing is linked."""
    from reviewer import schemas
    from reviewer.pipeline import calibrate_recommendation, verify_problems
    seen = {}

    class FakeLLM:
        def structured(self, system, blocks, schema, stage, effort=None):
            seen["schema"], seen["task"] = schema, blocks[0]["text"]
            return {"items": [{"index": 0, "verdict": "confirmed", "severity": "major", "claim_ids": ["C2", "C9"],
                               "contradicts_claim": True, "reason": "r"},
                              {"index": 1, "verdict": "confirmed", "severity": "major", "claim_ids": ["C1"],
                               "contradicts_claim": False, "reason": "r"}]}, []

    claims = [{"id": "C1", "statement": "a", "importance": "primary"},
              {"id": "C2", "statement": "females upregulate", "importance": "primary"}]
    probs = lambda: [{"problem": "sentence contradicts the next", "severity": "major", "citations": []},  # noqa: E731
                     {"problem": "a side table row is off", "severity": "major", "citations": []}]
    review = {"documented_problems": probs(), "recommendation": {"decision": "Major revision"},
              "evidence_check": [{"claim_id": "C1", "verdict": "Supported", "evidence": []},
                                 {"claim_id": "C2", "verdict": "Supported", "evidence": []}]}
    out = verify_problems(FakeLLM(), "P", review, [], log=lambda *a: None, claims=claims)
    assert seen["schema"] is schemas.VERIFY_LINKED and "females upregulate" in seen["task"]
    assert out["documented_problems"][0]["contradicts_claims"] == ["C2"]  # C9 is not a claim of this paper
    labels = {e["claim_id"]: e["label"] for e in calibrate_recommendation(claims, out, [])["evidence_check"]}
    assert labels == {"C1": "Verified", "C2": "Contradicted"}, labels
    plain = verify_problems(FakeLLM(), "P", {"documented_problems": probs()}, [], log=lambda *a: None)
    assert seen["schema"] is schemas.VERIFY and "contradicts_claims" not in plain["documented_problems"][0]

def test_scanned_pdf_is_flagged():
    """A main PDF without a text layer gets a warning; a normal one (even with some figure-only pages) does not."""
    from types import SimpleNamespace

    from reviewer.pipeline import text_layer_warning
    from reviewer.render import render_dossier
    text = "word " * 200
    assert text_layer_warning(SimpleNamespace(main_pdf=SimpleNamespace(pages=[text] * 11 + ["", ""]))) == ""
    w = text_layer_warning(SimpleNamespace(main_pdf=SimpleNamespace(pages=["", " ", "Fig. 1", text])))
    assert "scanned" in w
    assert text_layer_warning(SimpleNamespace(main_pdf=None)) == ""
    assert "> **Warning:**" in render_dossier({"paper_id": "P", "claims": [], "review": {}, "ingest_warnings": [w]})

def test_any_paper_folder_gets_reviewed():
    """Folders without a PDF are papers too: a Word or HTML manuscript becomes the main text (and is citable as
    'paper'), a corrupt PDF is reported instead of failing the paper, hidden folders are ignored."""
    import zipfile

    from reviewer.ingest import bundle_for_prompt, discover_papers, load_paper
    sent = "The mean reduction was 4.2 mmHg in the treated group of sixty participants overall."
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        for n in ("a_word", "b_html", "c_bad_pdf", "d_empty", ".git", "__MACOSX"):
            (root / n).mkdir()
        with zipfile.ZipFile(root / "a_word" / "ms.docx", "w") as z:
            z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + "".join(f"<w:p><w:r><w:t>{i}. {sent}</w:t></w:r></w:p>" for i in range(12))
                       + "</w:body></w:document>")
        (root / "b_html" / "article.html").write_text("<html><head><style>x{}</style></head><body>"
                                                      + "".join(f"<p>{i}. {sent} &amp; more</p>" for i in range(12)) + "</body></html>", encoding="utf-8")
        (root / "c_bad_pdf" / "paper.pdf").write_bytes(b"not a pdf at all" * 100)
        (root / "c_bad_pdf" / "data.csv").write_text("x,y\n1,2\n", encoding="utf-8")
        assert [p.name for p in discover_papers(root)] == ["a_word", "b_html", "c_bad_pdf", "d_empty"]
        for n, main in (("a_word", "ms.docx"), ("b_html", "article.html")):
            b = load_paper(root / n)
            assert b.main_pdf is None and b.main_text == main, (n, b.main_text)
            assert f"The paper's text is the file {main}" in bundle_for_prompt(b)
            r = CitationResolver(b).resolve({"source": "paper", "quote": sent})
            assert r.ok and r.source == main, r
        assert "<style>" not in load_paper(root / "b_html").data_files[0].searchable
        b = load_paper(root / "c_bad_pdf")
        assert b.main_pdf is None and b.unreadable and t not in b.unreadable[0], b.unreadable  # no local path
        assert [x.rel_path for x in b.data_files] == ["data.csv", "paper.pdf"]


def test_wrong_key_stops_the_run_early():
    """A rejected key or unknown model stops the run before any review (free token-count call, stub server)."""
    import os
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    import run_review
    status = {"code": 401}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length", 0)))
            c = status["code"]
            body = json.dumps({"input_tokens": 3} if c == 200 else
                              {"type": "error", "error": {"type": "authentication_error", "message": "no"}}).encode()
            self.send_response(c)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    old = {k: os.environ.get(k) for k in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY")}
    os.environ.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{srv.server_port}", ANTHROPIC_API_KEY="stub")
    try:
        assert "AuthenticationError" in (run_review.check_access(["claude-haiku-5-5"]) or "")
        status["code"] = 200
        assert run_review.check_access(["claude-haiku-5-5", None]) is None
    finally:
        srv.shutdown()
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_pdf_words_set_as_separate_spans_are_not_glued():
    """A justified PDF stores each word on its own, with no space character: the text must still read as words."""
    import pymupdf

    from reviewer.ingest import read_pdf
    words = "The allele frequency was significantly higher in late onset familial patients".split()
    with tempfile.TemporaryDirectory() as t:
        doc = pymupdf.open()
        page = doc.new_page()
        x = 72.0
        for w in words:
            page.insert_text((x, 100), w, fontsize=10)
            x += pymupdf.get_text_length(w, fontsize=10) + 3.2
        doc.save(Path(t) / "p.pdf")
        doc.close()
        d = read_pdf(Path(t) / "p.pdf", "p.pdf")
    assert " ".join(words) in d.pages[0], d.pages[0]


def test_a_larger_body_line_is_not_taken_for_a_section_heading():
    """A scanned paper prints some body lines in a larger font. A line that ends on a function word, or ends a sentence
    begun on the line before, is not a heading; a real heading still is."""
    import pymupdf

    from reviewer.ingest import read_pdf
    body = ["The binding of apolipoprotein E to the peptide was measured in samples",
            "from patients with late onset familial disease and from matched controls",
            "using the same protocol for every sample that was described before and",
            "Kathleen Bryan Alzheimer Disease Research Center Brain Bank.",
            "The antiserum stained plaques in every tissue that was examined here.",
            "ApoE surrounding blood vessels was similar in appearance to",
            "the staining seen in plaques of the same patients in this series."]
    with tempfile.TemporaryDirectory() as t:
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 80), "Immunoblot Detection", fontsize=14)
        y = 110
        for i, line in enumerate(body):
            page.insert_text((72, y), line, fontsize=13 if i in (3, 5) else 10)
            y += 16
        doc.save(Path(t) / "p.pdf")
        doc.close()
        d = read_pdf(Path(t) / "p.pdf", "p.pdf")
    sections = {ln.section for ln in d.lines}
    assert "Immunoblot Detection" in sections, sections
    assert not any(s.startswith(("ApoE surrounding", "Kathleen Bryan")) for s in sections), sections


def test_the_same_problem_reported_twice_is_merged_and_rounding_is_minor():
    """The main review and the error hunt often report one problem twice: one copy stays, the most severe, with the
    citations of both. A difference explained by rounding alone is minor; a label such as "Table 4" is not a value."""
    from reviewer.pipeline import tidy_problems

    def cite(q):
        return {"source": "paper.pdf", "page": 5, "quote": q}
    a = {"problem": "Garbled sentence: 8.4% 'had no risk allele at half or more'.", "severity": "minor",
         "citations": [cite("and 8.4% had no risk allele at half or more")]}
    b = {"problem": "Results say 8.4% had no risk allele at half or more loci; the Discussion says the opposite.",
         "severity": "major", "citations": [cite("had no risk allele at half or more (9 of 18 SNPs) of the loci."),
                                             cite("only a small percentage of people had at least one risk allele")]}
    other = {"problem": "Survival is 3.8 months in the text but 3.8 years in Table 4.", "severity": "major",
             "citations": [cite("a median overall survival of 3.8 months")]}
    rounding = {"problem": "The Abstract says at most 4% were reclassified; the Results report 4.1%.", "severity": "major",
                "citations": [cite("reclassification of, at most, 4% of the subjects")]}
    notes: list = []
    out = tidy_problems({"documented_problems": [a, b, other, rounding]}, notes)["documented_problems"]
    assert len(out) == 3, notes
    assert out[0]["severity"] == "major" and len(out[0]["citations"]) == 3
    assert out[1]["severity"] == "major", "3.8 months vs years is not rounding"
    assert out[2]["severity"] == "minor"


def test_figures_and_tables_after_the_references_are_their_own_sections():
    """Science prints figure legends and tables after the reference list: a quote from them is not in 'References'.
    A larger row label inside such a table is not a heading."""
    import pymupdf

    from reviewer.ingest import read_pdf
    with tempfile.TemporaryDirectory() as t:
        doc = pymupdf.open()
        page = doc.new_page()
        rows = [("References and Notes", 14), ("1. A. Author, J. Biol. 2, 3 (2001).", 10),
                ("Fig. 2. Overall survival according to mutation status.", 10),
                ("Table 1. Summary of genomic analyses", 10), ("Copy number analysis", 13),
                ("Number of samples analyzed 22", 10)]
        y = 80
        for text, size in rows:
            page.insert_text((72, y), text, fontsize=size)
            y += 20
        doc.save(Path(t) / "p.pdf")
        doc.close()
        d = read_pdf(Path(t) / "p.pdf", "p.pdf")
    by_text = {ln.text: ln.section for ln in d.lines}
    assert by_text["Fig. 2. Overall survival according to mutation status."] == "Fig. 2", by_text
    assert by_text["Number of samples analyzed 22"] == "Table 1", by_text


def test_the_final_review_is_written_in_two_parallel_parts_and_joined():
    """The long final answer sets the pace of a paper: its two parts are requested at the same time on the same
    conversation and joined into one review with every section."""
    import threading
    import types

    from reviewer import schemas
    from reviewer.llm import Claude

    cite = [{"source": "paper.pdf", "page": 1, "locator": "Abstract", "quote": "q"}]
    answers = {
        "evidence_check": {"evidence_check": [{"claim_id": "C1", "verdict": "Supported", "confidence": "High",
                                               "rationale": "r", "evidence": []}],
                           "recommendation": {"decision": "Minor revision", "confidence": "Medium", "rationale": "r"}},
        "documented_problems": {"data_code_check": {"verified": [], "failed": [], "not_run": []},
                                "documented_problems": [{"problem": "p", "category": "results", "severity": "major",
                                                         "claim_ids": [], "citations": cite}],
                                "missing_information": [], "questions_for_authors": []},
    }
    running, peak, lock = [0], [0], threading.Lock()
    barrier = threading.Barrier(2, timeout=5)

    def fake_request(system, messages, schema, stage, tools=None, tool_choice=None, effort=None, started=None):
        def msg(text):
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)], stop_reason="end_turn")
        if schema is None:
            return msg("DONE")
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        barrier.wait()  # both parts are in flight at once
        with lock:
            running[0] -= 1
        key = next(k for k in answers if k in schema["properties"])
        return msg(json.dumps(answers[key]))

    llm = Claude.__new__(Claude)
    llm.effort, llm.step_effort, llm.log = "medium", "low", lambda *a: None
    llm._request = fake_request
    sandbox = types.SimpleNamespace(paper_id="p")
    review, convo = llm.agent("sys", [{"type": "text", "text": "bundle"}], schemas.REVIEW, sandbox, "review",
                              final_parts=schemas.REVIEW_PARTS)
    assert peak[0] == 2
    assert set(review) == set(schemas.REVIEW["properties"])
    assert review["evidence_check"][0]["claim_id"] == "C1" and review["documented_problems"][0]["problem"] == "p"
    assert json.loads(convo[-1]["content"][0]["text"])["recommendation"]["decision"] == "Minor revision"


def test_the_notebook_is_valid_and_runs_the_same_command():
    """notebooks/provenance_review.ipynb is valid JSON, every code cell compiles, and it runs run_review.py."""
    nb = json.loads((Path(__file__).resolve().parents[1] / "notebooks" / "provenance_review.ipynb").read_text(encoding="utf-8"))
    code = ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]
    for i, c in enumerate(code):
        compile(c, f"cell-{i}", "exec")
    assert any('"run_review.py", "--collection"' in c and '"--check"' in c for c in code)
    assert any('"--out"' in c for c in code)
    assert not any("sk-ant" in c for c in code), "no key in the notebook"


def test_the_openai_backend_runs_the_agent_loop_and_the_two_part_answer():
    """GPT through the Chat Completions API (faked here): a run_python call, DONE, then the final answer in two
    schema-constrained parts that are joined; a model that refuses reasoning_effort is asked again without it;
    every call is priced."""
    import os
    import types

    from reviewer import schemas
    from reviewer.openai_llm import OpenAI

    cite = [{"source": "paper.pdf", "page": 1, "locator": "Abstract", "quote": "q"}]
    parts = {
        "evidence_check": {"evidence_check": [{"claim_id": "C1", "verdict": "Supported", "confidence": "High",
                                               "rationale": "r", "evidence": []}],
                           "recommendation": {"decision": "Minor revision", "confidence": "Medium", "rationale": "r"}},
        "documented_problems": {"data_code_check": {"verified": [], "failed": [], "not_run": []},
                                "documented_problems": [{"problem": "p", "category": "results", "severity": "major",
                                                         "claim_ids": [], "citations": cite}],
                                "missing_information": [], "questions_for_authors": []},
    }
    seen = []

    def send(path, body=None):
        seen.append(body)
        if "reasoning_effort" in body:
            return 400, {}, json.dumps({"error": {"message": "Unsupported parameter: 'reasoning_effort'"}})
        usage = {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 800}}
        rf = body.get("response_format")
        if rf:
            props = rf["json_schema"]["schema"]["properties"]
            key = next(k for k in parts if k in props)
            msg = {"role": "assistant", "content": json.dumps(parts[key])}
        elif not any(m["role"] == "tool" for m in body["messages"]):
            msg = {"role": "assistant", "content": None, "tool_calls": [{"id": "t1", "type": "function", "function": {
                "name": "run_python", "arguments": json.dumps({"purpose": "check", "code": "print(1)"})}}]}
        else:
            msg = {"role": "assistant", "content": "DONE"}
        return 200, {}, json.dumps({"model": "gpt-test", "usage": usage,
                                    "choices": [{"message": msg, "finish_reason": "stop"}]})

    os.environ["OPENAI_API_KEY"] = "test-key"
    try:
        llm = OpenAI(model="gpt-test", effort="medium", price=(1.0, 10.0, 0.1))
    finally:
        del os.environ["OPENAI_API_KEY"]
    llm._send = send
    ran = []
    sandbox = types.SimpleNamespace(paper_id="p", run=lambda code, purpose: ran.append(code) or {
        "file": "repro/step_01.py", "output_file": "repro/step_01.out.txt", "line_offset": 0, "ok": True, "output": "1"})
    review, convo = llm.agent("sys", [{"type": "text", "text": "bundle"}], schemas.REVIEW, sandbox, "review",
                              final_parts=schemas.REVIEW_PARTS)
    assert ran == ["print(1)"]
    assert set(review) == set(schemas.REVIEW["properties"])
    assert review["documented_problems"][0]["problem"] == "p" and review["evidence_check"][0]["claim_id"] == "C1"
    assert llm._no_effort and not any("reasoning_effort" in b for b in seen[1:])
    assert any(m.get("role") == "tool" and m["tool_call_id"] == "t1" for m in seen[-1]["messages"])
    assert llm.usage.calls == 4 and abs(llm.usage.cost_usd - 4 * (200 * 1 + 100 * 10 + 800 * 0.1) / 1e6) < 1e-9


def test_a_quote_with_a_changed_number_is_not_a_citation():
    """Spacing and punctuation may differ between quote and source; a decimal point or a number may not."""
    text = ("The event rate fell by 15% in the treated group over twelve months of follow-up (P = 0.04).\n"
            "In the placebo group the rate was 1.5 per 100 person-years.")
    lines = [PdfLine(1, l, "Results") for l in text.splitlines()]
    r = CitationResolver(PaperBundle("P1", Path("."), PdfDoc("paper.pdf", [text], lines, []), [], [], ""))
    q = lambda s: r.resolve({"source": "paper.pdf", "page": 1, "quote": s})
    assert q("The event rate fell by 15% in the treated group").status == "exact"
    assert q("the event rate fell by 15 % in the treated   group").ok          # spacing is free
    assert not q("The event rate fell by 1.5% in the treated group").ok        # a decimal point is not
    assert not q("The event rate fell by 45% in the treated group over twelve months of follow-up (P = 0.04)").ok
    assert q("the rate was 1.5 per 100 person-years").status == "exact"
    assert not q("the rate was 15 per 100 person-years").ok


def test_the_cited_page_wins_when_the_quote_is_printed_twice():
    s = "The genotype score was associated with incident diabetes after adjustment."
    pages = ["Abstract\n" + s, "Other text on page two.", "Table 3 results\n" + s]
    lines = [PdfLine(i + 1, l, "S") for i, p in enumerate(pages) for l in p.splitlines()]
    r = CitationResolver(PaperBundle("P1", Path("."), PdfDoc("paper.pdf", pages, lines, []), [], [], ""))
    assert r.resolve({"source": "paper.pdf", "page": 3, "quote": s}).page == 3
    assert r.resolve({"source": "paper.pdf", "page": 2, "quote": s}).page == 1   # not on the cited page: the first one
    assert r.resolve({"source": "paper.pdf", "quote": s}).page == 1


def test_a_loose_pdf_beside_the_paper_folders_does_not_merge_the_collection():
    from reviewer.ingest import discover_papers
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        for n in ("p1", "p2"):
            (root / n).mkdir()
            (root / n / "article.pdf").write_bytes(b"%PDF-1.4")
        (root / "instructions.pdf").write_bytes(b"%PDF-1.4")
        assert [p.name for p in discover_papers(root)] == ["p1", "p2"]
        one = root / "p1"                                  # one paper: its PDF with supplements and data beside it
        (one / "supplements").mkdir()
        (one / "supplements" / "s1.pdf").write_bytes(b"%PDF-1.4")
        (one / "data").mkdir()
        (one / "data" / "extra.pdf").write_bytes(b"%PDF-1.4")
        assert discover_papers(one) == [one.resolve()]


def test_csv_files_keep_every_row_whatever_the_delimiter():
    from reviewer.formats import read_tables
    with tempfile.TemporaryDirectory() as t:
        f = Path(t) / "semi.csv"
        f.write_text("id;group;value\n1;A;3,5\n2;B;4,25\n3;C;7\n", encoding="utf-8")
        assert read_tables(f)["(csv)"].values.tolist() == [["id", "group", "value"], ["1", "A", "3,5"], ["2", "B", "4,25"], ["3", "C", "7"]]
        g = Path(t) / "ragged.csv"
        g.write_text("Table S1. A title line\na,b,c\n1,2,3\n4,5,6,7\n", encoding="utf-8")
        df = read_tables(g)["(csv)"]
        assert df.shape == (4, 4) and df.values.tolist()[3] == ["4", "5", "6", "7"]
        h = Path(t) / "plain.csv"
        h.write_text('a,b\n1,"x, y"\n', encoding="utf-8")
        assert read_tables(h)["(csv)"].values.tolist() == [["a", "b"], ["1", "x, y"]]


def test_two_findings_each_called_the_copy_of_the_other_keep_one():
    from reviewer.pipeline import _merge_hunts, verify_problems

    class FakeLLM:
        def structured(self, system, blocks, schema, stage, effort=None):
            return {"items": [{"index": 0, "verdict": "confirmed", "severity": "major", "reason": ""},
                              {"index": 1, "verdict": "duplicate", "severity": "major", "reason": "same as #2"},
                              {"index": 2, "verdict": "duplicate", "severity": "major", "reason": "same as #1"},
                              {"index": 3, "verdict": "duplicate", "severity": "minor", "reason": "same as #0"}]}, None

    c = lambda q: [{"source": "paper.pdf", "page": 1, "locator": "", "quote": q}]
    review = {"documented_problems": [
        {"problem": "The abstract reports 0.681 but Table 2 reports 0.581", "severity": "major", "citations": c("0.681")},
        {"problem": "No independent validation cohort was used for the classifier", "severity": "major", "citations": c("trained and tested")},
        {"problem": "The classifier lacks validation in an independent cohort", "severity": "major", "citations": c("trained and tested")},
        {"problem": "Abstract 0.681 disagrees with the Table 2 value 0.581", "severity": "minor", "citations": c("0.581")}]}
    verify_problems(FakeLLM(), "P1", review, [], log=lambda *a: None)
    kept = [p["problem"] for p in review["documented_problems"]]
    assert len(kept) == 2 and kept[1].startswith("No independent validation"), kept

    class Fut:
        def result(self, timeout=None):
            return {"problems": [{"problem": "x", "claim_ids": ["abstract_claim_7"], "citations": [{"quote": "q"}]}]}, None

    class P:
        resolver = None
    import reviewer.pipeline as pl
    old, pl.verify_citations = pl.verify_citations, lambda *a, **k: 0
    try:
        rv = {}
        assert _merge_hunts(rv, [Fut()], P(), [], []) == 1
    finally:
        pl.verify_citations = old
    assert rv["documented_problems"][0]["claim_ids"] == []   # the hunt never saw the claims: its ids are not kept


def test_sandbox_prints_unicode_and_keeps_a_long_purpose_out_of_the_code():
    import os

    from reviewer.sandbox import Sandbox
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "p").mkdir()
        os.environ["DEMO_API_KEY"] = "not-a-real-key"
        try:
            r = Sandbox(Path(t) / "p", Path(t) / "r", "p").run(
                'import os\nprint("β ≤ 0.05 ±", os.environ.get("DEMO_API_KEY"))', "Check claim C1\nand also C2")
        finally:
            del os.environ["DEMO_API_KEY"]
    assert r["ok"] and "β ≤ 0.05 ± None" in r["output"], r["output"]


def test_script_output_names_no_folder_of_this_machine():
    """A traceback names the script by its full path: the output says repro/... instead, so it is the same in every
    run folder (a recorded run replays exactly) and shows no local path."""
    from reviewer.sandbox import Sandbox
    with tempfile.TemporaryDirectory() as t:
        (Path(t) / "p").mkdir()
        r = Sandbox(Path(t) / "p", Path(t) / "run" / "r", "p").run("import os; print(os.environ['PAPER_DIR']); 1/0")
    out = r["output"]
    assert not r["ok"] and "ZeroDivisionError" in out and 'repro/step_01.py' in out and "PAPER_DIR" in out, out
    assert str(Path(t)) not in out and Path(t).as_posix() not in out, out


def test_a_replay_finds_a_reply_by_position_when_a_tool_output_differs():
    """If a script prints something slightly different on replay, the reply is found by paper, stage and position."""
    from reviewer import recording
    base = {"model": "m", "system": "s", "messages": [{"role": "user", "content": "paper"},
                                                       {"role": "assistant", "content": "", "tool_calls": []},
                                                       {"role": "tool", "tool_call_id": "1", "content": "Z = 5.07 (run A)"}]}
    with tempfile.TemporaryDirectory() as d:
        rec = recording.Recorder("record")
        rec.put("openai", "review", base, {"data": "DONE"})
        rec.save(Path(d), {})
        rep = recording.Recorder("replay", Path(d) / recording.FILE)
        other = dict(base, messages=base["messages"][:2] + [dict(base["messages"][2], content="Z = 5.07 (run B)")])
        assert rep.get("openai", "review", other) == {"data": "DONE"} and rep.hits["loose"] == 1
        try:
            rep.get("openai", "review", dict(base, messages=base["messages"][:1]))
            raise AssertionError("expected a miss")
        except recording.ReplayMiss:
            pass


def test_an_acronym_is_a_cohort_only_when_written_as_one():
    from types import SimpleNamespace

    from reviewer.checks import shared_resource_signals
    def sig(text):
        doc = PdfDoc("paper.pdf", [text], [PdfLine(1, text, "S")], [])
        return shared_resource_signals(SimpleNamespace(all_pdfs=lambda: [doc], data_files=[], main_pdf=doc, other_pdfs=[]))
    assert sig("The flow diagram shows that these genes encode proteins.")["cohorts_or_resources"] == []
    assert sig("Replicated in DIAGRAM and the framingham offspring study.")["cohorts_or_resources"] == ["Framingham", "DIAGRAM"]



def test_resources_the_paper_cites_are_found_with_their_place_and_status():
    import tempfile
    from types import SimpleNamespace

    from reviewer.resources import cited_resources, fetch_cited, needs_fetch, prompt_block
    p1 = "Title page"
    p2 = ("Data are deposited in GEO under GSE12345 and the code is at https://github.com/lab/fast-\nreview. "
          "Genotypes are in dbGaP phs000007.v29.p10; other data are available upon reasonable request. See Table S2.")
    doc = PdfDoc("paper.pdf", [p1, p2], [PdfLine(2, p2, "S")], [])
    data = [SimpleNamespace(rel_path="data/GSE12345_series_matrix.txt")]
    b = SimpleNamespace(paper_id="P", all_pdfs=lambda: [doc], data_files=data, main_pdf=doc, other_pdfs=[])
    res = {(r["kind"], r["id"]): r for r in cited_resources(b)}
    assert res[("GEO", "GSE12345")]["status"] == "in folder", res
    gh = res[("GitHub", "github.com/lab/fast-review")]  # an address broken at a hyphen is joined again
    assert gh["status"] == "not found by name" and gh["citation"]["page"] == 2
    assert res[("dbGaP", "phs000007.v29.p10")]["access"] == "controlled"
    assert ("On request", "data or code on request") in res and any(k[0] == "Supplementary" for k in res)
    assert "GSE12345" in prompt_block(list(res.values()))
    # nothing is downloaded for what needs an account or is already there; no network is touched here
    only = [r for r in res.values() if r["kind"] in ("GEO", "dbGaP")]
    with tempfile.TemporaryDirectory() as d:
        assert fetch_cited(Path(d), only, Path(d) / "cited", log=lambda *a: None) == []
        f = Path(d) / "paper"
        f.mkdir()
        (f / "paper.pdf").write_bytes(b"%PDF")
        (f / "README.md").write_text("x")
        assert needs_fetch(f, "auto") and not needs_fetch(f, "off")
        (f / "data.csv").write_text("a,b")
        assert not needs_fetch(f, "auto") and needs_fetch(f, "all")


def test_a_finished_run_is_rechecked_without_a_model():
    """--audit: every citation is looked up again in its file (on its page) and the inputs against their SHA-256."""
    from reviewer import audit
    with tempfile.TemporaryDirectory() as d:
        coll, out = Path(d) / "papers", Path(d) / "run"
        (coll / "P1").mkdir(parents=True)
        b = make_bundle(coll / "P1")
        (out / "P1").mkdir(parents=True)
        dossier = {"paper_id": "P1", "claims": [{"claim_id": "C1", "citations": [
            {"paper_id": "P1", "source": "paper.pdf", "page": 1, "quote": "The odds ratio was 2.60 (95% CI, 1.68 to 4.02)"},
            {"paper_id": "P1", "source": "data/t.csv", "page": 0, "quote": "placebo 206 41"}]}]}
        (out / "P1" / "dossier.json").write_text(json.dumps(dossier), encoding="utf-8")
        (out / "run_report.json").write_text(json.dumps({"inputs": {"P1": audit.fingerprints(coll / "P1")}}), encoding="utf-8")
        real = audit.load_paper
        audit.load_paper = lambda folder: b
        try:
            r = audit.audit_run(coll, out, log=lambda *a: None)
            assert r["ok"] and r["verified"] == r["citations"] == 2, r
            dossier["claims"][0]["citations"][0]["page"] = 5  # the quote exists, but not on the page cited
            dossier["claims"][0]["citations"][1]["quote"] = "placebo 999 41"  # a changed number
            (out / "P1" / "dossier.json").write_text(json.dumps(dossier), encoding="utf-8")
            (coll / "P1" / "data" / "t.csv").write_text("group,n,deaths\ntreated,204,26\n", encoding="utf-8")
            r = audit.audit_run(coll, out, log=lambda *a: None)
            assert not r["ok"] and r["verified"] == 0 and len(r["failed"]) == 2
            assert r["files_changed"] == ["P1/data/t.csv"]
            assert (out / "citation_recheck.json").is_file()
        finally:
            audit.load_paper = real


def test_a_recorded_run_replays_without_calling_any_model():
    """Every reply is recorded; a replay answers from the recording (Claude and GPT) and never calls the API."""
    import os
    from anthropic.types import parsed_message

    from reviewer import llm, recording
    from reviewer.openai_llm import OpenAI

    schema = {"type": "object", "properties": {"verdict": {"type": "string"}}, "required": ["verdict"],
              "additionalProperties": False}
    reply = {"id": "m1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_reason": "end_turn",
             "stop_sequence": None, "content": [{"type": "text", "text": '{"verdict": "Verified"}'}],
             "usage": {"input_tokens": 10, "output_tokens": 5}}

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter([])

        def get_final_message(self):
            return parsed_message.ParsedMessage.model_validate(reply)

    sent = []

    class Live:
        class messages:
            @staticmethod
            def stream(**kw):
                sent.append(kw)
                return Stream()

    class Offline:
        class messages:
            @staticmethod
            def stream(**kw):
                raise AssertionError("a replay must not call the API")

    def gpt_send(path, body=None):
        sent.append(body)
        return 200, {}, json.dumps({"model": "gpt-6-luna", "usage": {"prompt_tokens": 9, "completion_tokens": 3},
                                    "choices": [{"message": {"role": "assistant", "content": '{"verdict": "Contradicted"}'},
                                                 "finish_reason": "stop"}]})

    def no_send(path, body=None):
        raise AssertionError("a replay must not call the API")

    user = [{"type": "text", "text": "the paper"}]
    os.environ["OPENAI_API_KEY"] = "test-key"
    try:
        with tempfile.TemporaryDirectory() as d:
            recording.RECORDER = recording.Recorder("record")
            c = llm.Claude("claude-haiku-5-5", use_fallbacks=False, api_key="x")
            c.client = Live
            g = OpenAI(model="gpt-6-luna")
            g._send = gpt_send
            first = (c.structured("sys", user, schema, "extract")[0], g.structured("sys", user, schema, "extract")[0])
            assert first == ({"verdict": "Verified"}, {"verdict": "Contradicted"}) and len(sent) == 2
            assert recording.RECORDER.save(Path(d), {}).name == recording.FILE

            recording.RECORDER = recording.Recorder("replay", Path(d) / recording.FILE)
            c2 = llm.Claude("claude-haiku-5-5", use_fallbacks=False, api_key="x")
            c2.client = Offline
            g2 = OpenAI(model="gpt-6-luna")
            g2._send = no_send
            again = (c2.structured("sys", user, schema, "extract")[0], g2.structured("sys", user, schema, "extract")[0])
            assert again == first and recording.RECORDER.hits["exact"] == 2
            assert c2.usage.cost_usd == 0 and c2.usage.calls == 1
            try:  # a request that was never recorded stops the replay instead of calling a model
                g2.structured("sys", [{"type": "text", "text": "another paper"}], schema, "extract")
                raise AssertionError("expected a replay miss")
            except recording.ReplayMiss:
                pass
    finally:
        recording.RECORDER = None
        del os.environ["OPENAI_API_KEY"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
