# Provenance — a traceable paper reviewer (write-up)

> Code: https://github.com/pangel1005/Provenance-Paper-Reviewer (MIT). Run it with one command; see the README.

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
| **Reproducibility** (10) | One install, one command; a free check without a key; every re-analysis saved as a script with its output; pinned dependencies; Docker. | 34 offline tests; tested from a clean clone on Windows |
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
     the review is then requested in one call whose JSON schema is enforced by the API.
   - **Error hunt.** Two short calls with a different prompt (numbers; wording) that only proof-read the paper
     against a checklist: the same quantity with different values, totals, estimate/CI/P, a number contradicting
     its own sentence or units, data vs text, causal or overstated language, sentences that contradict each other.
     They run **at the same time** as the agent, so they add no waiting time.
5. **Citation verifier**, with one repair round that also asks for citations for findings that arrived without any.
6. **Second referee.** Re-reads each problem using only its verified citations: confirms it, lowers its severity,
   or drops it (not shown / duplicate). This is the main defence against false positives.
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

Every run also writes `index.html`, an offline viewer. Clicking any citation opens the evidence itself: the PDF
page with the passage highlighted, the table rows with the cited cell, or the reproduction script with the line
marked. A judge can check any finding in seconds. Two 3D charts give the overview: a *claim landscape* with one block
per claim (height: verified quotes behind it; colour: Verified, Contradicted or Cannot be assessed), and per paper an
*evidence skyline* with one block per page, data sheet or reproduction step. Every block opens its source. The page
keeps one layout for every paper: moving to the next one (← →) re-sets the readouts, blocks and sections in place, so
two papers can be compared section by section. The page is laid out as a dashboard with the chart in the middle: the
papers and a heatmap of problems by category on one side, the figures and the contradicted claims on the other. Under
the chart, a timeline draws one bar per paper of the run. Long texts are folded: each problem and claim is one line
that opens on click or from the chart. The
labels switch between Spanish and English, and a run with `--lang es` writes the dossiers themselves in Spanish
(quotes stay verbatim). Citations are compact chips that show their quote on hover, and secondary detail opens on
demand. For a live demonstration, `launcher.py` serves the same page with a New review button: each paper's stages
advance under the chart as the run goes on, and each dossier joins the charts the moment it is written.

## Design decisions

* **Python instead of "reasoning" about numbers**: LLMs make arithmetic mistakes; code does not.
* **One command** (`python run_review.py --collection ... --out ...`), no manual steps. With `--check`, judges can
  confirm in about 20 s, without a key, that the system reads every file of their collection.
* **Low cost and time.** One cheap model (Claude Haiku 5.5) for every stage; medium thinking for the final review,
  low for intermediate steps. All papers run in parallel; the paper prefix is prompt-cached, and each Excel sheet is
  parsed once per run and shared with the reproduction scripts (identical values).
* **Swappable provider.** Claude by default; Gemini as an alternative with a fallback chain; a local Ollama model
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

**Model search.** We tried Claude Haiku, Sonnet and Opus; Gemini flash-lite, flash and hydrogen; Gemma 4; and local
models through Ollama. The main lesson: **a second, independent reading is worth more than a bigger model.** Haiku
alone found 7/8 on v3; Haiku plus a parallel Haiku error hunt finds 8/8 for about $0.01 more per paper; Sonnet as
hunter and verifier cost 6× more and found 7/8, because its stricter verifier discarded a real error.

**Starter collection (5 papers), final run of the submitted code: 120 s and $0.225 in total, about $0.045 per
paper.** 358 citations verified in the dossiers; 4 that did not verify were removed. The 28 main claims came out
15 Verified, 7 Contradicted and 6 Cannot be assessed. Earlier runs took 120–180 s and $0.12–0.23; the best kept 343
citations and rejected none. A re-validation with the final code found all 8 planted errors of v3 (135 s and $0.22 for the
starter papers, 324 citations kept, none rejected); the validation run before it found 7/8 (H8 missed): single runs
vary a little. Writing the final answer in two parallel parts brought the average time per paper from 104 s to
86 s for about $0.006 more per paper (the planted-error test above ran just before this change; the hunts
that find most planted errors are unchanged). Highlights across our runs, all with verified verbatim
locations:

* **Strittmatter 1993:** the reported Z = 2.44 (P = 0.014) cannot be reproduced. The paper's own means and standard
  errors give Z ≈ 5.1, and the Table 1 counts give Z ≈ 7.1. Graded critical and confirmed by the second referee.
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
* Starter collection: **120 s** wall-clock for the 5 papers in parallel in the final run (82–111 s per paper),
  40 calls.
* Cost: **$0.225 per collection, $0.045 per paper** at list prices (range $0.027–0.073); earlier runs $0.12–0.20.
* Alternatives: Google Gemini (`gemini-4-hydrogen`, about $0.60 per paper at list price); a local Ollama model for
  offline testing only.
* No web search, and the model never touches the network; the sandbox has none. The only outside material is what
  the paper itself cites (rule 5(a)(ii), as the organisers clarified): code finds the accession numbers, repositories,
  archives and supplements a paper names, lists them in its dossier with the page where they are named, and, for a
  paper whose folder holds only its PDF, downloads the public ones from the archive the paper names
  (`--fetch-cited`, size-capped; `off` disables it). Nothing looks for other people's assessments (rule 5(b)).
