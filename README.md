# Traceable Paper Reviewer — AI Robotix Hackathon

An AI system that reviews every paper in a collection, **re-runs the analyses it can from the supplied data**,
and writes one review dossier per paper plus a collection summary, in which **every finding points to a
verbatim, machine-verified location** (paper ID + file + PDF page + section/table/figure, or data sheet + row/cell,
or reproduction script + line).

```
python run_review.py --collection path/to/collection --out outputs
```

### For the judges: key, model, command

| | |
|---|---|
| **API key variable** | `GEMINI_API_KEY` (`GOOGLE_API_KEY` also works). Alternative: `ANTHROPIC_API_KEY`. The key is read only from the environment and never written anywhere. |
| **Model** | `gemini-4-hydrogen` on the Google Gemini API, thinking level `high`. With only `ANTHROPIC_API_KEY` set, the provider switches automatically to `claude-opus-5-5`. |
| **Install** | `pip install -r requirements.txt` (Python ≥ 3.10) |
| **Run** | `python run_review.py --collection <folder with one sub-folder per paper> --out <output folder>` |
| **Check without a key** | `python run_review.py --collection <folder> --check` reads every paper and data file, runs the numeric checks and reports anything it cannot read (about 20 s for the starter collection) |
| **Docker (optional)** | `docker build -t paper-reviewer .` then `docker run --rm -e GEMINI_API_KEY -v <collection>:/data:ro -v <out>:/out paper-reviewer` |
| **Results** | `<out>/<paper_id>/dossier.md` (one per paper), `<out>/collection_summary.md`, `<out>/run_report.json` (time, tokens, cost), and **`<out>/index.html`**, an offline viewer where every citation opens the cited PDF page with the passage highlighted, the cited table cell or the reproduction-script line |

Papers from any field are accepted in the starter folder layout. The system reads PDF, CSV/TSV, Excel, ODS, Stata,
SPSS, Parquet/Feather, R data, Word, JSON/text and code files, and ZIP archives (listed and opened in the sandbox).
All papers are reviewed in parallel (up to 8; `--workers` changes it). Web search and retrieval are not available to
the model.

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
| 2. Deterministic checks | `reviewer/checks.py` | Model-free recomputation from the text: `a/b (p%)` percentages, ratio estimates inside their 95% CI, log-scale CI symmetry (allowing for rounding), P value recomputed from a ratio CI, and *statcheck*-style χ²/t/F/z → P. Each hit already carries page + quote. **Leads for the model:** abstract numbers found nowhere else, small-table data values missing from the paper, and quantifiers that contradict a count in the same sentence. Also extracts cohort names and accession IDs (dbGaP, GEO, Synapse, …) for cross-paper overlap. |
| 3. Claim extraction | `reviewer/pipeline.py`, `prompts.EXTRACT_TASK` | One structured-output call: ≤150-word summary, design/sample, 4–8 main claims with reported numbers, which supplied files can test each claim, what any correction/erratum changes. |
| 4. Reproduction agent | `reviewer/gemini_llm.py` / `llm.py`, `reviewer/sandbox.py` | Tool loop with a single tool, `run_python`. The model loads the data files, recomputes counts, percentages, CIs, tests, model metrics…; prints `REPORTED x / REPRODUCED y / MATCH`. Each call is saved as `repro/step_NN.py` + `step_NN.out.txt`, runs in an isolated process (`python -I`, timeout, no network, no API keys in its environment). When no data are supplied it still recomputes what the printed numbers allow (e.g. tests from 2×2 tables). It then writes the review as JSON. |
| 5. Citation verifier | `reviewer/locate.py` | For PDFs: normalised (ligatures, dashes, hyphenation, case, whitespace) exact search, then 12-char shingle coverage ≥ 75 % on one page; page and section are rewritten from the match; figure/table labels not present in the document are flagged. For tables: the quoted value must be in a cell, or all quoted numbers (rounded to the quoted precision) and words must be on one row → `sheet 'Table S6', cell D45`. For code/outputs: exact line → `lines 12-14`. Failures are sent back to the model once to fix; the better version is kept. |
| 6. Verification + calibration | `pipeline.verify_problems`, `pipeline._postprocess`, `pipeline.calibrate_recommendation` | An independent second-referee call re-reads every documented problem with its cited evidence: *confirmed* (severity re-graded), *overstated* (lowered) or *not shown* (dropped). A verdict left without verifiable evidence → *Cannot be assessed* (Low). Problems and data checks without a surviving citation are dropped. Every claim gets an evaluation. The recommendation cannot contradict the review's own findings: a critical problem or an unsupported primary claim → at least *Major revision*; a major problem, any unsupported claim or a failed reproduction → at least *Minor revision*; ≥ 1/3 of claims not assessable → confidence at most *Medium*. A claim cannot stay *Supported* when the review itself documents a major/critical problem with it or a failed reproduction of it (→ *Partially supported*). Every adjustment is written into the dossier. |
| 7. Dossier | `reviewer/render.py` | Summary · Main claims · Evidence check (verdict + confidence + cited evidence) · Data and code check (verified / failed / not run) · Reporting gaps (documented problems **separate from** missing information) · Questions for the authors · Recommendation with confidence. Also `dossier.json`, `citation_audit.json` and `repro/`. |
| 8. Collection | `reviewer/collection.py` | Deterministic overlaps (identical file hashes, shared cohort names, accession IDs — each with the page and sentence where every paper mentions it) + one synthesis call: conflicting findings, studies sharing data, common weaknesses, further evidence needed. Every item must carry citations, which are verified against each paper's own files; items left without a verified citation are dropped (and logged). |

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
| `--workers` | all papers (max 8) | papers reviewed in parallel |
| `--max-steps` | 12 | Python executions per paper |
| `--papers a b` | all | review a subset |
| `--check` | off | offline pre-flight: what can be read in each paper folder; no API key, no model calls |
| `--effort` / `--step-effort` | `high` / `medium` | thinking level for extraction + final review / for the intermediate script-writing steps |
| `--resume` | off | re-use dossiers already in `--out`, review only missing/failed papers, rebuild the summary |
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
  index.html + viewer_assets/       offline viewer: click any citation to see the cited page/cell/line
```

The viewer can be rebuilt for any finished run with `python -m reviewer.viewer --out <out> --collection <collection>`.

Offline tests (no key, no data): `python tests/test_offline.py`.

To measure recall on planted errors: `python tools/plant_errors.py --src <collection> --dst <copy> --spec tools/planted_spec_v2.json`,
run the reviewer on the copy, then `python tools/score_planted.py --out <run> --key <copy>/../planted_answer_key.json`.

## 4. Results on the starter collection

### Planted-error test (recall)

`tools/planted_spec.json` plants five errors into copies of two papers — the kind judges plant: a changed
number in the abstract, a data file that disagrees with a figure legend, a results-text number that disagrees
with the figure legend, a 95% CI that contradicts its P value, and a count that contradicts the paper's own
wording ("nearly all" with 5 of 16). PDF edits are made with redaction + re-insertion, as an editor would.

| Planted error | Detected | How |
|---|---|---|
| E1 abstract C statistic 0.581 → 0.681 | yes | cross-check abstract vs Table 3 vs data CSV |
| E2 Figure 1B data file 169 → 196 cases | yes | reproduction: CSV totals 282 ≠ 255 cases in the paper |
| E3 median survival 1.1 → 2.1 years in text | yes | text vs Fig. 2 legend vs data CSV |
| E4 HR 95% CI 2.1–6.5 → 0.8–6.5 | yes | model + deterministic check (P from CI ≈ 0.014 vs reported < 0.001) |
| E5 "5 of 6" → "5 of 16" secondary GBMs | yes | overclaim vs own numbers; Fisher test recomputed P = 0.012 vs reported < 0.001 |

**Recall 5/5, 115 citations kept, 0 rejected** (`python tools/score_planted.py --out <run> --key <answer key>`).

### Planted-error benchmark v2 and model comparison

`tools/planted_spec_v2.json` adds three harder plants to all four papers with data: a data-file value that
contradicts Table 1 (E6, Strittmatter), an abstract P value 0.11 → 0.011 that turns a null result into a
significant one (E7, Meigs) and an abstract denominator 812 → 182 that breaks the specificity claim (E8, Cohen).
The scorer also reports the severity each detection received and every *major/critical* problem that matches no
plant (false-positive candidates, read by hand). Same code, same settings (`--max-steps 8`, all 4 papers in
parallel, no model fallback), one run each:

| Model (provider) | Recall | Graded major or higher | Citations kept / rejected | Wall-clock | Cost per collection |
|---|---|---|---|---|---|
| `claude-haiku-5-5` (Anthropic), run 1 | **8 / 8** | 8 / 8 | **310 / 0** | **293 s** | **$0.14** billed (list price) |
| `claude-haiku-5-5`, run 2 (stability) | **8 / 8** | 8 / 8 | 341 / 0 | 346 s | $0.15 |
| `claude-sonnet-5-5` (Anthropic), Parsons only | 3 / 3 | 2 / 3 (E5 only as *Partially supported*) | 47 / 0 | 87 s | $0.33 for one paper (≈ 9× Haiku) |
| `gemini-3.5-flash-lite` (Gemini, free tier) | 7 / 8 (missed E3) | 6 / 7 (E5 minor) | 99 / 3 | 366 s | $0 (≈ $0.28 at an estimated paid price) |
| `gemini-3.5-flash-lite`, previous code (no quantifier leads, weaker severity rule) | 7 / 8 (missed E5) | 5 / 7 (E7, E8 minor) | 98 / 0 | 473 s | $0 |
| `gemini-3.1-flash-lite`, first code version | 6 / 8 | – | 95 / 0 | 1 502 s (503 errors) | $0 |

On Haiku every unmatched major problem we read was a real issue in the original paper. Example: the
Strittmatter Z = 2.44 cannot be reproduced from the reported allele frequencies, which a stronger model had also
found on the unmodified starter paper. `gemini-4-hydrogen` could not be benchmarked on v2: its free-tier quota
is about 20 requests a day, roughly one paper. Gemma 4 (31B, 26B-A4B) answered `503 high demand` every time
we tried it. `gemini-3.8-flash` ran out of its daily free quota partway through its one paper.

In Haiku run 2, Meigs first failed: the model returned malformed JSON in the prompt-specified-JSON mode. The
system now asks once for a corrected copy (`llm._json_or_retry`, covered by an offline test). After that fix
Meigs was re-reviewed with `--resume` and run 2 also found all 8 plants.

**Local models.** We tried `qwen3:8b` locally through Ollama on an 8 GB RTX 4060 Ti. With a 20 k-token paper
context the model did not fit in VRAM (31 % of it ran on the CPU). Claim extraction alone took 652 s, and a full
review needs about ten such calls, so roughly two hours per paper. Its output was usable (5 claims, 9 of 10
citations verified), but it is far too slow. Judges would also need the same hardware. Local models are
therefore not a supported provider.

Two code changes, both inspired by published error-detection work, removed the previous misses:

* **Cross-document number leads** (`checks.number_audit`): every number in the abstract must appear somewhere
  else in the paper, supplements or data, and every value in a small data table must appear in the paper.
  Mismatches are handed to the model as leads with exact locations. This catches E1, E2, E6 and E7 without the
  model having to notice them.
* **Quantifier-vs-count leads** (`checks.quantifier_leads`): "nearly all", "most", "the majority"… followed
  in the same sentence by a count `a of n` that is below the quantifier's meaning (E5: "nearly all" with 5 of 16).
  It fires once on the planted copy and never on the five unmodified papers.

An **independent second-referee call** (`pipeline.verify_problems`) then re-reads each documented problem with
its citations and returns *confirmed / overstated / not shown*. Problems it cannot confirm are dropped, which is
the main defence against false positives. Detector-then-verifier is the pattern that the error-detection
benchmarks we read found most reliable.

### Starter collection

Full run on the five starter papers (`python run_review.py --collection AI_Robotix_Hackathon_Papers --out outputs/run2`).
Outputs are not committed (they quote competition data); they are reproduced by the command.

| Paper | Verdicts (S / P / N / C) | Documented problems | Reproduction (verified / failed / not run) | Recommendation | Citations kept / rejected |
|---|---|---|---|---|---|
| 01 Meigs 2008 | 3 / 1 / 0 / 3 | 1 major, 2 minor | 2 / 0 / 2 | Minor revision (Medium) | 39 / 0 |
| 02 Cohen 2018 | 6 / 1 / 0 / 0 | 1 minor | 1 / 1 / 0 | Minor revision (High) | 33 / 0 |
| 03 Strittmatter 1993 | 3 / 1 / 0 / 2 | 1 major | 1 / 1 / 0 | Minor revision (Medium) | 23 / 0 |
| 04 Parsons 2008 | 6 / 0 / 0 / 0 | none | 2 / 0 / 0 | Accept (High) | 18 / 0 |
| 05 Mathys 2019 | 3 / 1 / 0 / 0 | 1 major | 1 / 1 / 0 | Minor revision (High) | 16 / 0 |

S = Supported, P = Partially supported, N = Not supported, C = Cannot be assessed.
**129 citations verified, 0 rejected** in the dossiers, plus 6 verified, 0 rejected in the collection summary.

Findings worth noting (all with verbatim, verified locations in the dossiers):

* **Strittmatter 1993:** the abstract reports Z = 2.44, P = 0.014 for the APOE-ε4 allele frequency difference
  (0.50 ± 0.06 vs 0.16 ± 0.03). Recomputing from the reported frequencies and sample sizes gives Z ≈ 4.9,
  P ≈ 1e-6 (`repro/step_06.out.txt`). The direction holds, but the printed statistic cannot be reproduced.
* **Cohen 2018 (CancerSEEK):** the text says two mutations were detected in 47% of the 805 primary cancers;
  counting the supplied Table S2 gives 27%.
* **Mathys 2019:** the supplied author correction says the `early.pathology.mean` / `late.pathology.mean` column
  labels in Supplementary Table 2 are swapped. The reviewer flags this as a major problem, re-counts DEGs from the
  spreadsheet and reports that the Figure 2b counts could not be reproduced exactly.
* **Meigs 2008:** Figure 1B counts and likelihood ratios, and the Table 3 C statistics, were reproduced from the
  supplied CSV files; the published correction (changed P value, corrected Figure 1A curves) is flagged.
* **Collection:** no data file, cohort name or accession ID is shared between papers, so the summary reports no
  shared data. The two Alzheimer papers are about different questions (genetic association vs single-nucleus
  transcriptomics) and are not reported as conflicting. Common weaknesses (published corrections, results that depend
  on controlled-access data) are cited per paper.

*Limitation of this run:* because of free-tier quotas (section 6), Parsons and Mathys were reviewed mostly by
`gemini-3.1-flash-lite`, a much smaller model. They received fewer reproduction steps (4 and 8 versus 9–11) and
found fewer problems. Their dossiers are still fully cited, but they are the least thorough in this run.

## 5. Documented failure

**Failure: a planted error was found but mis-weighted.** In the planted-error test (section 4) we changed the
abstract of Meigs et al. so that the C statistic *with* the genotype score read **0.681** instead of 0.581.
The system did find it — it quoted the abstract sentence, Table 3 and the data file side by side and asked the
authors about it — but it rated the problem **minor** ("typographical") and still rated claim C1
**Supported (High confidence)** and the paper **Minor revision**.

*Why it happened:* the model saw that the Results text, Table 3 and the CSV all agreed on 0.581, concluded the
abstract was a transcription slip, and our prompt had no rule tying the severity of a numeric inconsistency to
*what the number supports*. But 0.681 would mean the genotype score raises discrimination by +0.147 instead of
+0.047, i.e. the abstract — the part most readers rely on — overstates the paper's own main result threefold.

*Fix:* two explicit rules were added to the system prompt (`reviewer/prompts.py`): a claim whose supporting
numbers are misreported anywhere (abstract included) is at most *Partially supported*; and a wrong or
inconsistent key number, sample size, effect size, CI or P value is at least **major**. Because a prompt rule is only a request, we also
added a deterministic check (`pipeline.calibrate_recommendation`): the final recommendation cannot be milder than
the documented problems allow (a major problem → at least *Minor revision*). In the starter run this raised three
*Accept* recommendations to *Minor revision*, and each change is recorded in the dossier. The rest of the pipeline
(detection, citations) was already correct, which is why the failure was cheap to fix: it was a calibration
rule, not a missing capability.

*Second, operational failure:* the first full run stalled because the free Gemini tier allows ~20 requests per
model per day and one paper needs 12–18. The run was rescued by adding a model fallback chain
(`reviewer/gemini_llm.py`) that switches to the next model when a quota is exhausted, and strips
model-specific thought signatures from the conversation so the switch can happen mid-review.

## 6. Run details

| | |
|---|---|
| Provider | Google Gemini API (`generativelanguage.googleapis.com`), free tier, via `google-genai` 3.7.0 |
| Primary model | `gemini-4-hydrogen`, thinking level `high` |
| Fallback chain (used when a model's daily quota runs out) | `gemini-3.6-flash` → `gemini-3.5-flash` → `gemini-3.8-flash` → `gemini-3.7-flash` → `gemini-3.1-flash-lite` |
| Calls actually served, starter run | hydrogen 17, 3.6-flash 18, 3.5-flash 2, 3.1-flash-lite 25 (the counts are recorded in every dossier footer and in `run_report.json`) |
| Other dependencies | Python 3.11, PyMuPDF, pandas, NumPy, SciPy, statsmodels, scikit-learn, lifelines, openpyxl, xlrd, pyreadr, pyreadstat, pyarrow (exact versions in `requirements.txt`) |
| Second provider | Anthropic API via `anthropic` 2.17.0 (`--provider anthropic`). Benchmarked with `claude-haiku-5-5` (section 4): $0.035 per paper, 4–5 min per paper. When a schema is too large for constrained decoding on a model, that stage falls back to JSON specified in the prompt, still parsed and citation-verified. |
| Tokens, starter collection | 1.13 M input, 0.17 M output (including thinking), 62 calls |
| Time, starter collection | 1 476 s (24.6 min) wall-clock for all 5 papers and the summary, 3 papers in parallel on the free tier; per paper 314–1 142 s, mostly spent waiting for rate limits |
| Cost, starter collection | **$0** billed (free tier). At the `gemini-4-hydrogen` list price ($1.50 / $7.50 per M input / output tokens, $0.075 per M cached input) the same tokens cost about **$3.02 per collection, $0.60 per paper** (range $0.30–0.77). `run_report.json` prices each call by the model that served it; override with `--price-in/--price-out`. |

Most of the wall-clock time is waiting: the free tier allows a few requests per minute and about 20 per model per
day, and it often answers `503 busy`. The pipeline retries with back-off and switches model when needed. On a paid
tier, with no rate limits and every paper reviewed in parallel, the collection should take about as long as its
slowest paper: an estimated 5–10 minutes. We could not measure this on a paid key.

Parsons was reviewed a second time with `--resume` after the first full run (the first pass had only
`gemini-3.1-flash-lite` available). The time above is from the first full run. Parsons' second review took 828 s.

No web search, retrieval or other external tool was available to the model in any run.

## 7. Competition rules compliance

* **Evidence = supplied collection only.** No web search or retrieval tool is given to the model; the sandbox
  refuses network libraries and runs with a dead proxy; the prompt forbids outside knowledge as evidence.
* **Disclosed endpoints only:** Google Gemini API (default) or Anthropic API (optional).
* **No credentials in files:** keys are read from environment variables, removed from the sandbox environment,
  and never written to outputs.
* **Competition data is not in this repository** (`.gitignore` excludes it).
* **No hand-editing of judged output:** dossiers are produced only by `run_review.py`.

## 8. Dependencies and credits

This project is released under the MIT License (`LICENSE`).

PyMuPDF (AGPL-3.0 / commercial), pandas, NumPy, SciPy, statsmodels, scikit-learn (BSD), lifelines (MIT),
openpyxl (MIT), xlrd (BSD), pyreadr (AGPL-3.0), pyreadstat, pyarrow, google-genai (Apache-2.0), anthropic (MIT).
All are OSI-approved licenses that allow commercial use. No code or data was reused from other projects. The idea of
recomputing P values from reported test statistics follows *statcheck* (Nuijten et al.).
