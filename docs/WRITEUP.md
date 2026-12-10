# Provenance — a traceable paper reviewer (write-up)

> Code: https://github.com/pangel1005/Provenance-Paper-Reviewer (MIT). Run it with one command or from a notebook (Kaggle, Colab); see the README.

## The problem

Reviewers rarely have time to re-run code or check every number, and their reports seldom say *where* the
evidence is. Our system does both: it **re-does the analyses** from the supplied data, and it **backs every
statement with a citation that code has verified** against the actual file.

## At a glance: each judging criterion

| Criterion | What Provenance does | Evidence |
|---|---|---|
| **Traceability** (25) | The model must quote; code finds every quote in the cited file and rewrites its location (paper ID, file, page, section, table cell or script line). A quote it cannot find is removed, never shown, and a verdict left without evidence becomes *Cannot be assessed*. | 358 citations verified on the starter collection, 4 removed automatically; every one opens on its highlighted PDF page in the viewer |
| **Review quality** (30) | Re-runs the analyses in a Python sandbox, then two independent error hunts and a second referee. All seven dossier sections, with documented problems kept apart from missing information. | 8 of 8 hard planted errors found with the final code (7/8 in an earlier run); 28 claims: 15 Verified, 7 Contradicted, 6 Cannot be assessed |
| **Judgment under uncertainty** (10) | *Cannot be assessed* when the material is missing; confidence capped when a third of the claims cannot be assessed; a recommendation cannot contradict the review's own findings, nor go beyond what strong evidence allows; doubts become questions for the authors. | Every adjustment is written into the dossier |
| **Reproducibility** (10) | One install, one command, or a notebook for Kaggle and Colab; runs with a Claude, GPT or Gemini key; a free check without a key; `--audit` re-checks every citation and input file without a model; `--replay` repeats a whole recorded review with no key and no cost; every re-analysis saved as a script with its output; pinned dependencies; Docker. | 40 offline tests; tested from a clean clone on Windows; GPT-6 Luna also finds 8 / 8 planted errors |
| **Speed** (10) | Everything that can start at once does: claim extraction, the error hunts and the re-analysis start together, papers run in parallel, and the long final answer is written in two parts at the same time. | **86 s per paper** on average with the final code (62–110 s); the 5 papers in about 2 minutes |
| **Cost** (10) | The cheapest Claude model for every stage. Code, not a bigger model, guarantees the citations. | **$0.22–0.28 for the 5 papers, about $0.05 per paper**; Sonnet and Opus found the same planted errors at 13× and 30× the cost |
| **Write-up** (5) | This document, in English and Spanish, with a documented failure and the full run details. | `docs/WRITEUP.md`, `docs/WRITEUP_es.md` |

## Core idea: never trust the model about *where* something is

1. The model must cite with a **verbatim quote**: 8–40 words of a PDF, the exact value of a table cell, or a line
   of a reproduction script.
2. A deterministic resolver finds that quote in the real file (PDF, CSV/XLSX, code, reproduction outputs) and
   **rewrites the location** (page, section, table/figure, sheet + row/cell, lines) from where it actually is.
3. Quotes that cannot be found are removed and logged in `citation_audit.json`; the model gets one round to
   replace them. A verdict left without verifiable evidence drops automatically to **Cannot be assessed**.

A fabricated citation therefore cannot reach a dossier (the competition scores it zero).

## How it works

1. **Ingest.** Text per page with section headings and table/figure captions; tables with spreadsheet
   coordinates; R objects (`.rda`); numbered code; a SHA-256 hash of every file. Text edited into a PDF —
   including the first or last line of a paragraph — is re-attached to its sentence; otherwise extraction moves it
   out of context, which is exactly what happens to planted errors.
2. **Deterministic checks and leads** (no model): `a/b (p%)` percentages, an estimate inside its 95% CI, CI
   symmetry, P recomputed from the CI, χ²/t/F/z → P (*statcheck*-style); **abstract numbers that occur nowhere
   else**, data values missing from the paper, and **quantifiers contradicted by their own count** ("nearly all"
   with 5 of 16). Leads reach the model with their exact location.
3. **Claim extraction** (LLM, structured JSON): a summary of at most 150 words and 4–8 main claims with their
   numbers and citations.
4. **Two independent readings, in parallel:**
   - **Reproduction agent** (LLM + Python). Its only tool, `run_python`, runs in an isolated process with no
     network: it loads the data, recomputes, and compares (`REPORTED x | REPRODUCED y | MATCH`). Every step is saved
     as `repro/step_NN.py` plus its output and becomes citable evidence. When its checks are done it replies DONE;
     the review is then written in two parts at the same time (the verdict on each claim; the findings), each
     under a JSON schema the API enforces, and joined.
   - **Error hunt.** Two short calls with a different prompt (numbers; wording) that only proof-read the paper
     against a checklist: the same quantity with different values, totals, estimate/CI/P, a number contradicting
     its own sentence or units, data vs text, causal or overstated language, sentences that contradict each other.
     They run **at the same time** as the agent, so they add no waiting time.
5. **Citation verifier**, with one repair round that also asks for citations for findings that arrived without any.
6. **Second referee.** Re-reads each problem using only its verified citations: confirms it, lowers its severity,
   or drops it (not shown / duplicate). This is the main defence against false positives. Then code merges two
   findings that quote the same passage and name the same number, and grades a difference explained by rounding
   alone as minor.
7. **Deterministic calibration.**
   - A verdict without evidence becomes *Cannot be assessed*.
   - The recommendation cannot contradict the findings: a major problem forces at least *Minor revision*, a
     critical one at least *Major revision*.
   - A claim with a serious documented problem cannot stay *Supported*.
   - *Major revision* or *Reject* needs strong evidence: a critical problem, a contradicted primary claim, or a failed
     reproduction of a primary claim; otherwise *Minor revision*.
   - **Rubric labels.** Every claim gets one of the three labels the judges use: **Verified**, **Contradicted** or
     **Cannot be assessed**, derived deterministically from our four-level verdict. *Partially supported* becomes
     **Contradicted** only when something directly contradicts the claim (evidence marked as contradicting it, a
     failed reproduction of it, or a critical problem tied to it); otherwise **Verified**, with the caveat written
     out. The finer verdict stays in the dossier.
8. **Dossier** with the seven required sections, in Markdown and JSON, and a **collection summary**:
   deterministic overlaps (file hashes, cohorts, repository accession IDs) plus a synthesis with verified citations.

## Results viewer

Every run also writes `index.html`, an offline viewer. **Clicking any citation opens the evidence itself**: the PDF
page with the passage highlighted, the table rows with the cited cell, or the reproduction script with the line
marked, so a judge can check any finding in seconds. An *Annotated PDF* view puts the review's notes in the margin
beside the passages they cite. A chart gives one block per claim (height: verified quotes behind it; colour: its
label), and every block opens its source. The page reads in English or Spanish. For a live demonstration,
`launcher.py` serves the same page with an *Upload papers* button: drop a PDF or a folder, and each dossier appears
as soon as it is written.

## Design decisions

* **Python instead of "reasoning" about numbers**: LLMs make arithmetic mistakes; code does not.
* **One command** (`python run_review.py --collection ... --out ...`), no manual steps. With `--check`, judges can
  confirm in about 20 s, without a key, that the system reads every file of their collection.
* **Low cost and time.** One cheap model (Claude Haiku 5.5) for every stage; medium thinking for the final review,
  low for intermediate steps. All papers run in parallel; the paper prefix is prompt-cached, and each Excel sheet is
  parsed once per run and shared with the reproduction scripts (identical values).
* **Swappable provider.** Claude by default; GPT or Gemini as alternatives (8/8 planted errors with each); a local Ollama model
  for offline testing. Each stage can use another model (`--hunt-model`, `--verify-model`).
* **Any scientific field**: PDF, CSV/Excel, Stata, SPSS, Parquet, R data, Word, code and ZIP; the sandbox has
  SciPy, statsmodels, scikit-learn and lifelines to redo regressions, ROC curves and survival analyses.
* **There is always a dossier**: if anything fails, a fallback dossier is written (a missing dossier zeroes the
  collection).

## Results

**Planted errors.** We built three sets by editing copies of the starter papers (redaction plus re-insertion, as
an editor would). The final system detects:

| Set | Error types | Detected |
|---|---|---|
| v1 (5 errors) | abstract numbers, CSV vs legend, CI vs P, "nearly all" with 5 of 16 | **5 / 5** |
| v2 (8 errors, 4 papers) | the above plus P 0.11 → 0.011 and a denominator 812 → 182 | **8 / 8**, all graded major |
| v3 (8 hard errors, no automatic lead) | causal language, wrong category, an age contradicting "younger", units (months for years), "significant" with P = 0.37, a sentence contradicting the next one | **8 / 8**, all major |

**Each Claude model as the main model** (v3, every stage on that model, same code version):

| Model | v3 detected | Wall-clock | Per paper | Cost |
|---|---|---|---|---|
| Haiku 5.5 (default) | **8 / 8** | 134 s | 102–126 s | **$0.22** |
| Sonnet 5.5 | 8 / 8 | **94 s** | 42–81 s | $2.88 |
| Opus 5.5 | 8 / 8 | 185 s | 73–166 s | $6.51 |

All three detect everything, so Haiku stays the default: 13× cheaper than Sonnet and 30× cheaper than Opus.
Sonnet is faster only because it writes about 4× fewer output tokens.

**Other providers** (Dec 9; same code, every stage on that model). Judges can run the review with whichever key they
have: `--provider openai` reads `OPENAI_API_KEY`, `--provider gemini` reads `GEMINI_API_KEY`; with only one key set,
that provider is chosen without the flag.

| Main model | v3 recall | v3 time / cost (4 papers) | Starter collection time / cost (5 papers) |
|---|---|---|---|
| Claude Haiku 5.5 (default) | 8 / 8 | 134 s / $0.22 | 120 s / $0.225 |
| GPT-6 Luna (`--provider openai`) | **8 / 8** | 134 s / **$0.15** | 132 s / **$0.16** |
| Gemini 3.5 Flash (`--provider gemini`) | **8 / 8** | 145 s / $1.20 | – |

GPT-6 Luna matches Haiku on the planted errors at about 30 % lower cost. On the starter collection it raised fewer
problems (2 of 27 claims contradicted, against 7 of 28 for Haiku), so Haiku stays the default. Costs are list prices
as recorded by each run; the GPT-6 and Gemini prices come from third-party price tables and can be overridden with
`--price-in`/`--price-out`.

**Model search.** We tried Claude Haiku, Sonnet and Opus; Gemini flash-lite, flash and hydrogen; Gemma 4; and local
models through Ollama. The main lesson: **a second, independent reading is worth more than a bigger model.** Haiku
alone found 7/8 on v3; Haiku plus a parallel Haiku error hunt finds 8/8 for about $0.01 more per paper; Sonnet as
hunter and verifier cost 6× more and found 7/8, because its stricter verifier discarded a real error.

**Final numbers on the starter collection and the planted set** (Claude Haiku 5.5, default settings):

| Run | Papers | Time | Cost | Citations | Result |
|---|---|---|---|---|---|
| Starter collection, the run shown in the viewer | 5 | 120 s in parallel (82–111 s per paper) | $0.225 ($0.045 per paper) | 358 verified, 4 removed | 15 Verified · 7 Contradicted · 6 Cannot be assessed |
| Starter collection, final code (final answer in two parallel parts) | 5 | 126 s in parallel, **86 s per paper** on average (62–110 s) | $0.28 ($0.055 per paper) | 342 verified, 8 removed | 17 · 5 · 5 (27 claims) |
| Planted set v3, final review rules | 4 | 119 s in parallel | $0.18 | 1 removed | **8 / 8 planted errors detected** |

Single runs vary a little: the validation run before the last one found 7/8 (H8 missed), and the claim counts move
by one or two between runs. Splitting the final answer cut the time per paper from 104 s to 86 s for about $0.006
more per paper; the planted-error run above came just before that change, and the error hunts that find most
planted errors did not change. Highlights across our runs, all with verified verbatim locations:

* **Strittmatter 1993:** the reported Z = 2.44 (P = 0.014) cannot be reproduced. The paper's own means and standard
  errors give Z ≈ 5.1, and the Table 1 counts give Z ≈ 7.1. Graded major or critical depending on the run, and confirmed by the second referee.
* **Cohen 2018 (CancerSEEK):** the text says 47% of the 805 cancers had two mutations; counting the supplied
  Table S2 gives about 27% (found in one of nine Haiku runs, so not reliably).
* **Mathys 2019:** the authors' correction (swapped columns) is flagged, and the gene counts do not reproduce
  exactly.
* **Meigs 2008:** the Fig. 1B counts and the Table 3 C statistics were reproduced from the CSV files.
* **Collection:** no file, cohort or accession ID is shared between papers, so no shared data or false conflicts are
  reported.

**Known limits** (measured on our saved runs):

* **Labels vs detection.** Every planted error is *detected* as a documented problem, but only the errors the review
  ties to a claim change that claim's label: 5 of 8 on v3 with Haiku (6 of 8 with Opus). The error hunt runs before
  the claims exist, so its findings are not always linked to a claim.
* **The model's recommendations discriminate weakly.** Across 43 reviews of the unmodified papers and 98 of planted
  copies, the model recommends *Major revision* for 86% and 96% respectively, and finds about four "major" problems
  per paper in both groups (most of them real issues of the published papers). The rubric labels separate the groups
  much better — a primary claim is *Contradicted* in 52% of original reviews vs 94% of planted ones — so the final
  recommendation now uses them: *Major revision* requires a critical problem, a contradicted primary claim or a failed
  reproduction of a primary claim. On the same reviews that gives 66% vs 93%. The ceiling also lowers 7 of the 98
  planted reviews to *Minor revision*: those whose planted error was found but not tied to a claim (see above).
* Our planted errors are our own design; errors of other kinds may be detected less often.

## Documented failures

**A planted error was found but mis-weighted.** We changed the Meigs abstract C statistic from 0.581 to 0.681. The
system found it and cited the abstract, Table 3 and the CSV, but graded it *minor* and left the claim *Supported
(High)*, although that number overstates the paper's reported improvement threefold. The cause: the prompt did not
tie the severity of a numeric inconsistency to what the number supports. We fixed it with two explicit rules and a
deterministic calibration of the recommendation: a major problem forces at least *Minor revision*, and a critical
problem or an unsupported primary claim at least *Major revision*.

**A cheap model lost its own evidence.** In one run Haiku returned Parsons's evidence with no citations at all. The
system did the safe thing — no verifiable location, no verdict — so all 8 claims fell to *Cannot be assessed*, and
the dossier lost its evidence check. The repair round now also asks for citations for every finding without one.

**Our first label rule over-called.** When we moved to the rubric's three labels, the first rule turned every
partially supported claim with a major problem attached into *Contradicted*. On the unmodified papers that labelled
"IDH1 mutations are associated with younger age" *Contradicted* because of a survival-analysis denominator problem
that has nothing to do with age: the model links problems to claims loosely. The final rule requires a direct
contradiction; with it, the claims tied to five planted errors (H1, H2, H4, H5, H6) still come out *Contradicted*
with Haiku, and six with Opus.

There was also an operational failure: the free Gemini quota (about 20 requests per model per day) stopped the first
full run. We added a fallback chain of models, then moved to Claude Haiku, which does not have that limit.

## Models, providers and costs

* Provider: Anthropic API via `anthropic` 2.17.0. Environment variable: `ANTHROPIC_API_KEY`.
* Model: **`claude-haiku-5-5`** for every stage. Medium effort for the final review and the error hunt, low for
  extraction and intermediate steps. At most 8 Python executions per paper.
* Time and cost: see the table under *Results*. In short, **about 86–100 s and $0.045–0.055 per paper** at list
  prices, every call included (extraction, re-analysis, two error hunts, second referee, collection summary).
* Alternatives: OpenAI (`--provider openai`, `gpt-6-luna`, key `OPENAI_API_KEY`: 8 / 8 planted errors, about
  $0.03 per paper); Google Gemini (`--provider gemini`, `gemini-3.5-flash`: 8 / 8, about $0.30 per paper); a local
  Ollama model for offline testing only.
* No web search, and the model never touches the network; the sandbox has none. The only outside material is what
  the paper itself cites (rule 5(a)(ii), as the organisers clarified): code finds the accession numbers, repositories,
  archives and supplements a paper names, lists them in its dossier with the page where they are named, and, for a
  paper whose folder holds only its PDF, downloads the public ones from the archive the paper names
  (`--fetch-cited`, size-capped; `off` disables it). Nothing looks for other people's assessments (rule 5(b)).
