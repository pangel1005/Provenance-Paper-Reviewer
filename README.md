# Traceable Paper Reviewer — AI Robotix Hackathon

An AI system that reviews every paper in a collection, **re-runs the analyses it can from the supplied data**,
and writes one review dossier per paper plus a collection summary, in which **every finding points to a
verbatim, machine-verified location** (paper ID + file + PDF page + section/table/figure, or data sheet + row/cell,
or reproduction script + line).

```
python run_review.py --collection path/to/collection --out outputs
```

---

## 1. Why this design

The rubric rewards three things above all: catching real problems (30), **exact and correct citations** (25,
first tie-breaker, and *a fabricated citation scores zero*), and calibrated verdicts (10). So the system is built
around one rule: **the model is never trusted about where something is.** It must quote; code then finds the
quote in the actual file and rewrites the location from where it really is. Anything that cannot be found is
removed and logged. Verdicts whose evidence disappears are downgraded to *Cannot be assessed*.

The second idea is that a reviewer should **redo the analysis**, not summarise. An agent loop gives the model a
Python sandbox with the paper's data files; it recomputes reported numbers and every recomputation is saved as
a script plus its output, which then become citable evidence (`repro/step_03.out.txt, line 31`).

## 2. Pipeline

```
paper folder ──► 1. Ingest ──► 2. Deterministic checks ──► 3. Claim extraction (LLM) ──► 4. Reproduction agent (LLM + Python)
                                                                   │                               │
                                                                   ▼                               ▼
                                                     5. Citation verifier  ◄────────────  every citation
                                                        (+1 repair round)                       │
                                                                   ▼                               ▼
                                                     6. Calibration post-processing ──► 7. dossier.md / dossier.json
all dossiers ──► 8. Overlap detection (hashes, cohorts, accession IDs) + collection synthesis (LLM, verified cites)
```

| Step | Module | What it does |
|---|---|---|
| 1. Ingest | `reviewer/ingest.py` | PDF → text per page with detected section headings and figure/table captions (PyMuPDF). Stray text blocks are re-attached to the paragraph they sit in geometrically (text edited into a PDF is otherwise extracted out of its sentence). CSV/XLSX/XLS → per-sheet profiles with spreadsheet coordinates; `.rda` → R objects via `pyreadr`; code/text → line-numbered listings. Every file is hashed (SHA-256). |
| 2. Deterministic checks | `reviewer/checks.py` | Model-free recomputation from the text: `a/b (p%)` percentages, ratio estimates inside their 95% CI, log-scale CI symmetry (allowing for rounding), P value recomputed from a ratio CI, and *statcheck*-style χ²/t/F/z → P. Each hit already carries page + quote. Also extracts cohort names and accession IDs (dbGaP, GEO, Synapse, …) for cross-paper overlap. |
| 3. Claim extraction | `reviewer/pipeline.py`, `prompts.EXTRACT_TASK` | One structured-output call: ≤150-word summary, design/sample, 4–8 main claims with reported numbers, which supplied files can test each claim, what any correction/erratum changes. |
| 4. Reproduction agent | `reviewer/gemini_llm.py` / `llm.py`, `reviewer/sandbox.py` | Tool loop with a single tool, `run_python`. The model loads the data files, recomputes counts, percentages, CIs, tests, model metrics…; prints `REPORTED x / REPRODUCED y / MATCH`. Each call is saved as `repro/step_NN.py` + `step_NN.out.txt`, runs in an isolated process (`python -I`, timeout, no network, no API keys in its environment). When no data are supplied it still recomputes what the printed numbers allow (e.g. tests from 2×2 tables). It then writes the review as JSON. |
| 5. Citation verifier | `reviewer/locate.py` | For PDFs: normalised (ligatures, dashes, hyphenation, case, whitespace) exact search, then 12-char shingle coverage ≥ 75 % on one page; page and section are rewritten from the match; figure/table labels not present in the document are flagged. For tables: the quoted value must be in a cell, or all quoted numbers (rounded to the quoted precision) and words must be on one row → `sheet 'Table S6', cell D45`. For code/outputs: exact line → `lines 12-14`. Failures are sent back to the model once to fix; the better version is kept. |
| 6. Calibration | `pipeline._postprocess` | A verdict left without verifiable evidence → *Cannot be assessed* (Low). Problems and data checks without a surviving citation are dropped. Every claim gets an evaluation. |
| 7. Dossier | `reviewer/render.py` | Summary · Main claims · Evidence check (verdict + confidence + cited evidence) · Data and code check (verified / failed / not run) · Reporting gaps (documented problems **separate from** missing information) · Questions for the authors · Recommendation with confidence. Also `dossier.json`, `citation_audit.json` and `repro/`. |
| 8. Collection | `reviewer/collection.py` | Deterministic overlaps (identical file hashes, shared cohort names, accession IDs) + one synthesis call: conflicting findings, studies sharing data, common weaknesses, further evidence needed; its citations are verified against each paper's files. |

Robustness: every paper always gets a dossier — if anything fails, a fallback dossier is written with all claims
*Cannot be assessed* and the error recorded (a missing dossier zeroes the whole collection).

## 3. Setup and run

Requirements: Python ≥ 3.10.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Gemini (default provider)
export GEMINI_API_KEY=...            # PowerShell: $env:GEMINI_API_KEY="..."
python run_review.py --collection /path/to/collection --out outputs
```

The collection folder contains one sub-folder per paper (any PDF named `paper.pdf`, otherwise the largest top-level
PDF, is the main paper; other PDFs are supplements; every other file is treated as data/code/documentation).

Useful options:

| Option | Default | |
|---|---|---|
| `--provider gemini\|anthropic` | `gemini` | `anthropic` needs `ANTHROPIC_API_KEY` |
| `--model` | `gemini-4-hydrogen` / `claude-opus-5-5` | |
| `--fallbacks m1 m2 …` | built-in chain | Gemini models used when a model's quota is exhausted |
| `--workers` | 3 | papers reviewed in parallel |
| `--max-steps` | 14 | Python executions per paper |
| `--papers a b` | all | review a subset |
| `--price-in/--price-out` | | $/M tokens for the cost estimate |

Outputs (`--out`):

```
outputs/
  collection_summary.md / .json     collection summary (+ citation audit)
  run_report.json                   time, tokens, estimated cost per paper and in total
  <paper_id>/dossier.md             the review dossier
  <paper_id>/dossier.json           same content, machine-readable
  <paper_id>/citation_audit.json    every citation the model proposed: kept/rejected and why
  <paper_id>/repro/step_NN.py/.out.txt   reproduction scripts and their outputs
```

Offline tests (no key, no data): `python tests/test_offline.py`.

To measure recall on planted errors: `python tools/plant_errors.py --src <collection> --dst <copy> --spec tools/planted_spec.json`
then run the reviewer on the copy and compare with `planted_answer_key.json`.

## 4. Results on the starter collection

RESULTS_PLACEHOLDER

## 5. Documented failure

FAILURE_PLACEHOLDER

## 6. Run details

RUNDETAILS_PLACEHOLDER

## 7. Competition rules compliance

* **Evidence = supplied collection only.** No web search or retrieval tool is given to the model; the sandbox
  refuses network libraries and runs with a dead proxy; the prompt forbids outside knowledge as evidence.
* **Disclosed endpoints only:** Google Gemini API (default) or Anthropic API (optional).
* **No credentials in files:** keys are read from environment variables, removed from the sandbox environment,
  and never written to outputs.
* **Competition data is not in this repository** (`.gitignore` excludes it).
* **No hand-editing of judged output:** dossiers are produced only by `run_review.py`.

## 8. Dependencies and credits

PyMuPDF (AGPL-3.0 / commercial), pandas, NumPy, SciPy (BSD), openpyxl (MIT), xlrd (BSD), pyreadr (AGPL-3.0),
google-genai (Apache-2.0), anthropic (MIT). No code or data was reused from other projects. The idea of
recomputing P values from reported test statistics follows *statcheck* (Nuijten et al.).
