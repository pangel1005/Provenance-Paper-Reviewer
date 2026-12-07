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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
