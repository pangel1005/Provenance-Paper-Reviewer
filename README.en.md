# Provenance — a traceable paper reviewer

[Español](README.md) · **English**

*AI Robotix Hackathon entry.* Provenance reads each paper in a collection together with its supplements, data and
code. It **re-runs the analyses it can** in an isolated Python sandbox and labels every main claim **Verified**,
**Contradicted** or **Cannot be assessed**. It writes one review dossier per paper plus a collection summary.

**Every finding points to a verbatim quote that code has found in the cited file**: paper ID + file + PDF page +
section, or data sheet + cell, or reproduction script + line. A quote that cannot be found is removed, never shown.

| Results on the starter collection (final run) | |
|---|---|
| Papers / main claims | 5 papers, 28 claims: **15 Verified · 7 Contradicted · 6 Cannot be assessed** |
| Citations | **358 verified** verbatim in the dossiers; 4 that did not verify were removed automatically |
| Planted-error test (8 hard errors) | **8/8** found with the final code; 7/8 in the validation run before it ([section 4](docs/TECHNICAL.md#4-results)) |
| Time and cost | **2 minutes and $0.22 for all 5 papers** (≈ $0.045 per paper), Claude Haiku 5.5; with the final code **86 s per paper** on average, ≈ $0.055 |

**Why 7 of 28 and not 28 of 28?** *Contradicted* means the paper's own materials hold evidence against that claim. In
published, peer-reviewed papers most claims hold. A reviewer that contradicted every claim would be wrong, not
strict. Accuracy is measured by the planted-error test.

---

## How to try it (6 steps)

All you need is Python 3.10 or newer.

**Step 1. Download and install**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**Step 2. Download the competition papers.** They are not in this repository, because the rules do not allow
redistributing them. Go to the [competition data page](https://www.kaggle.com/competitions/ai-robotix-hackathon/data),
accept the rules and download the data (or use `kaggle competitions download -c ai-robotix-hackathon`). Unzip it
inside the project folder. In the next steps, `AI_Robotix_Hackathon_Papers` is that folder; if yours has another
name, use it.

Any other folder of papers works too, with one PDF or one subfolder per paper.

**Step 3. Free test, no key** (20 seconds). Checks that every file of the papers can be read.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --check
```

**Step 4. Set one key**, from any of these three providers:

| Provider | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recommended) | `export ANTHROPIC_API_KEY=your_key` | `$env:ANTHROPIC_API_KEY="your_key"` |
| GPT | `export OPENAI_API_KEY=your_key` | `$env:OPENAI_API_KEY="your_key"` |
| Gemini | `export GEMINI_API_KEY=your_key` | `$env:GEMINI_API_KEY="your_key"` |

**Step 5. Run the review** (2 minutes and about $0.22 for 5 papers with Claude).

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers
```

**Step 6. See the results.** Open `outputs/index.html` in a browser. Click any citation to see the quote highlighted
in the PDF, the cell in the table, or the line of the script.

The files are in the `outputs/` folder:

* `index.html`: the results page (works offline).
* `<paper>/dossier.md`: the review of each paper.
* `collection_summary.md`: the collection summary.
* `run_report.json`: time and cost.

### Check it without a key, at no cost

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --audit
```

Looks up every citation again in its file, with no model. On our run it found all 366 of 366.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --replay recorded_folder --out outputs_replay
```

Repeats a whole review from the recorded model replies, with no key. With the recorded run attached to the
submission, it gives the same 5 dossiers in 40 seconds.

### Other ways to try it

* **Kaggle (easiest, nothing to download):** open [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb)
  in a competition notebook, which already has the papers. Save your key in *Secrets* and run all cells. It also
  works on Colab.
* **Demo page:** run `python launcher.py` (on Windows, double-click `Iniciar_demo.bat`). It opens
  `http://127.0.0.1:8770`. Click **Upload papers**, drop the PDFs or folders, paste your key and click **Run the review**.
  The **Check only** option is free.

## Why Claude Haiku and not a bigger model

Measured on the 8 planted errors (4 papers), every model we tried finds them all: Haiku 5.5 8/8 for **$0.18–0.21**
(7/8 in one of four runs), Sonnet 5.5 8/8 for $2.88, Opus 5.5 8/8 for $6.51, GPT-6 Luna 8/8 for $0.15, Gemini 3.5
Flash 8/8 for $1.20. A bigger model costs 14–33× more for no measured gain, and as a second referee it did worse
(Sonnet and Opus each dropped one real error, 7/8). The recommendation itself follows deterministic rules, not the
model. `--preset max` and `--provider openai|gemini` are there for anyone who wants another model.

## What a dossier contains

The seven required sections, in this order:

1. **Summary** of the paper: design, sample and data sources.
2. **Main claims**, with what each one reports.
3. **Evidence check**: each claim labelled **Verified**, **Contradicted** or **Cannot be assessed**, with a confidence
   level, the reason and the cited evidence.
4. **Data and code check**: what was re-computed and matched, what failed, and what could not be run. The scripts
   are saved under `repro/`, and the dossier lists the resources the paper itself cites.
5. **Reporting gaps**: documented problems, kept apart from missing information.
6. **Questions for the authors.**
7. **Recommendation**, with its confidence.

## Repository layout

```
run_review.py          command-line entry point (what the judges run)
launcher.py            optional demo page: the same pipeline, started from the browser
Iniciar_demo.bat       Windows shortcut for the demo page
Dockerfile             optional container
requirements.txt       pinned dependencies
reviewer/              the pipeline (a Python package)
  ingest.py, formats.py  read PDFs, tables, R/Stata/SPSS/Parquet, Word/HTML, code and archives
  checks.py              deterministic numeric checks and cross-document number leads
  resources.py           the data, code and materials a paper itself cites (rule 5(a)(ii))
  pipeline.py            one paper end to end: claims, reproduction agent, error hunts, second referee, calibration
  llm.py, openai_llm.py, gemini_llm.py
                         model clients: Claude (default), GPT or Gemini
  prompts.py, schemas.py all model instructions and JSON schemas
  jsoncheck.py           schema validation and repair of model answers
  sandbox.py             runs the reviewer's Python in an isolated process with no network
  locate.py              finds every quote in its file and rewrites its location; drops what it cannot find
  audit.py               --audit: re-checks a finished run's citations and input files, no model call
  recording.py           records every model reply; --replay repeats a run from them, no key
  render.py              dossier.md and collection_summary.md
  collection.py          cross-paper overlaps and the collection summary
  viewer.py              the offline index.html
  xlsx_cache.py          each Excel sheet parsed once per run
tests/test_offline.py  40 tests that need no key, no data and no network: python tests/test_offline.py
notebooks/             the same run from a notebook (Kaggle, Colab, Jupyter)
evaluation/            planted-error test: sets v1–v3, plant_errors.py (makes the copies), score_planted.py (scores a run)
docs/                  write-ups (WRITEUP.md English, WRITEUP_es.md Spanish), TECHNICAL.md (technical documentation)
```

The system accepts papers from any field in the starter folder layout. It reads PDF, CSV/TSV, Excel, ODS, Stata,
SPSS, Parquet/Feather, R data, Word, JSON/text and code files, and ZIP archives. Papers are reviewed in parallel
(up to 8; `--workers` changes this). The model has no web search or retrieval tool.

## Documentation

* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): design, pipeline, setup options, all results, the documented failure, run
  details, rules compliance, dependencies.
* [`docs/WRITEUP.md`](docs/WRITEUP.md): the competition write-up.
