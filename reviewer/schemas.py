"""JSON schemas for each stage's structured output."""

VERDICTS = ["Supported", "Partially supported", "Not supported", "Cannot be assessed"]
DECISIONS = ["Accept", "Minor revision", "Major revision", "Reject"]
LEVELS = ["Low", "Medium", "High"]


def _obj(props: dict, required: list | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or list(props), "additionalProperties": False}


S = {"type": "string"}
I = {"type": "integer"}

CITATION = _obj({
    "source": {"type": "string", "description": "File path relative to the paper folder, e.g. 'paper.pdf', "
               "'supplements/correction.pdf', 'data/table_2.csv', 'repro/step_03.out.txt'."},
    "page": {"type": "integer", "description": "PDF page number from the '<<< file | PDF page N >>>' marker; 0 for non-PDF files."},
    "locator": {"type": "string", "description": "Most specific location: e.g. 'Results, Table 3, row \"Clinical risk factors\"', "
                "'Fig. 2 legend', \"sheet 'Table S6', row 45\", 'lines 12-18'."},
    "quote": {"type": "string", "description": "VERBATIM text copied from the source (8-40 words for PDFs; exact cell/row "
              "values for tables; an exact line for code/outputs). Never paraphrase."},
})
CITES = {"type": "array", "items": CITATION}

EXTRACT = _obj({
    "summary": {"type": "string", "description": "What the paper claims, <=150 words, neutral."},
    "study": _obj({
        "design": S, "population_and_sample_size": S,
        "data_sources": {"type": "array", "items": S},
        "key_methods": {"type": "array", "items": S},
    }),
    "claims": {"type": "array", "items": _obj({
        "id": {"type": "string", "description": "C1, C2, ..."},
        "statement": {"type": "string", "description": "The claim in one sentence, as strong as the authors state it."},
        "importance": {"type": "string", "enum": ["primary", "secondary"]},
        "reported_numbers": {"type": "string", "description": "Key numbers the authors give for this claim (or 'none')."},
        "testable_with_supplied_files": {"type": "string", "description": "Which supplied data/code files could test it, or 'none'."},
        "citations": CITES,
    })},
    "corrections_or_errata": {"type": "string", "description": "What any supplied correction/erratum changes, or 'none supplied'."},
})

CHECK_ITEM = _obj({
    "description": S,
    "reported_value": {"type": "string", "description": "What the paper reports (or 'n/a')."},
    "reproduced_value": {"type": "string", "description": "What we obtained (or 'n/a')."},
    "claim_ids": {"type": "array", "items": S},
    "citations": CITES,
})

PROBLEM = _obj({
    "problem": S,
    "category": {"type": "string", "enum": ["methods", "statistics", "results", "internal inconsistency", "data",
                                            "code", "figures/tables", "interpretation/overclaiming", "correction/erratum"]},
    "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
    "claim_ids": {"type": "array", "items": S},
    "citations": CITES,
})

HUNT = _obj({"problems": {"type": "array", "items": PROBLEM}})

REVIEW = _obj({
    "evidence_check": {"type": "array", "items": _obj({
        "claim_id": S,
        "verdict": {"type": "string", "enum": VERDICTS},
        "confidence": {"type": "string", "enum": LEVELS},
        "rationale": {"type": "string", "description": "2-5 sentences: why this verdict, what is and is not shown."},
        "evidence": {"type": "array", "items": _obj({
            "finding": S,
            "effect": {"type": "string", "enum": ["supports", "contradicts", "limits", "context"]},
            "citations": CITES,
        })},
    })},
    "data_code_check": _obj({
        "verified": {"type": "array", "items": CHECK_ITEM},
        "failed": {"type": "array", "items": CHECK_ITEM},
        "not_run": {"type": "array", "items": _obj({"description": S, "reason": S, "citations": CITES})},
    }),
    "documented_problems": {"type": "array", "items": PROBLEM},
    "missing_information": {"type": "array", "items": _obj({"item": S, "why_it_matters": S, "citations": CITES})},
    "questions_for_authors": {"type": "array", "items": _obj({"question": S, "citations": CITES})},
    "recommendation": _obj({
        "decision": {"type": "string", "enum": DECISIONS},
        "confidence": {"type": "string", "enum": LEVELS},
        "rationale": S,
    }),
})

# The final review is written in two parts at the same time (two calls on the same cached conversation):
# the verdict on each claim with the recommendation, and the findings. Together they are REVIEW.
REVIEW_PARTS = (
    _obj({k: REVIEW["properties"][k] for k in ("evidence_check", "recommendation")}),
    _obj({k: REVIEW["properties"][k] for k in ("data_code_check", "documented_problems", "missing_information",
                                               "questions_for_authors")}),
)

COLLECTION_CITATION = _obj({"paper_id": S, "source": S, "page": I, "locator": S, "quote": S})
COLL_CITES = {"type": "array", "items": COLLECTION_CITATION}

COLLECTION = _obj({
    "overview": {"type": "string", "description": "<=200 words on the collection as a whole."},
    "conflicting_findings": {"type": "array", "items": _obj({
        "description": S, "paper_ids": {"type": "array", "items": S}, "citations": COLL_CITES})},
    "shared_data": {"type": "array", "items": _obj({
        "resource": S, "paper_ids": {"type": "array", "items": S}, "evidence": S, "citations": COLL_CITES})},
    "common_weaknesses": {"type": "array", "items": _obj({"issue": S, "paper_ids": {"type": "array", "items": S},
                                                          "citations": COLL_CITES})},
    "further_evidence_needed": {"type": "array", "items": _obj({"need": S, "paper_ids": {"type": "array", "items": S},
                                                                "citations": COLL_CITES})},
})


VERIFY = _obj({"items": {"type": "array", "items": _obj({
    "index": I,
    "verdict": {"type": "string", "enum": ["confirmed", "overstated", "not_shown", "duplicate"]},
    "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
    "reason": S})}})

# the same, also linking each problem to the claims it bears on (--link-claims)
VERIFY_LINKED = _obj({"items": {"type": "array", "items": _obj({
    "index": I,
    "verdict": {"type": "string", "enum": ["confirmed", "overstated", "not_shown", "duplicate"]},
    "severity": {"type": "string", "enum": ["critical", "major", "minor"]},
    "claim_ids": {"type": "array", "items": S, "description": "ids of the main claims this problem bears on"},
    "contradicts_claim": {"type": "boolean", "description": "true only if the problem shows that a listed claim, "
                          "as stated, is wrong"},
    "reason": S})}})


REPAIR_PATCH = _obj({"fixes": {"type": "array", "items": _obj({
    "where": {"type": "string", "description": "The location exactly as listed in the request, e.g. 'documented_problems[3]'."},
    "citations": CITES})}})


# ---------------------------------------------------------------- compact form for the API
# The expanded REVIEW schema compiles to a grammar that is "too large" for constrained decoding on Haiku; with the
# repeated sub-objects defined once and referenced, it compiles, so the API guarantees valid JSON.
_SHARED = {"Citation": CITATION, "CheckItem": CHECK_ITEM, "Problem": PROBLEM}


def for_api(schema: dict) -> dict:
    """The same schema with repeated sub-objects moved to $defs and referenced with $ref."""
    import json
    canon = {json.dumps(v, sort_keys=True): k for k, v in _SHARED.items()}

    def rep(x, top=False):
        if isinstance(x, dict):
            if not top and json.dumps(x, sort_keys=True) in canon:
                return {"$ref": f"#/$defs/{canon[json.dumps(x, sort_keys=True)]}"}
            return {k: rep(v) for k, v in x.items()}
        if isinstance(x, list):
            return [rep(v) for v in x]
        return x

    out = rep(schema, top=True)
    used = {k for k in _SHARED if f'"#/$defs/{k}"' in json.dumps(out)}
    if not used:
        return schema
    defs = {k: rep(v, top=True) for k, v in _SHARED.items()}
    # a definition may itself reference another (Problem -> Citation)
    need = set(used)
    for k in list(used):
        need |= {d for d in _SHARED if f'"#/$defs/{d}"' in json.dumps(defs[k])}
    out["$defs"] = {k: defs[k] for k in sorted(need)}
    return out
