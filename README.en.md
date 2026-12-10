# Provenance — a traceable paper reviewer

[Español](README.md) · **English** · [▶ Watch the video (2:41)](https://www.youtube.com/watch?v=cvZVM7-bQZk)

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

## What is in this repository

**Only two files are needed to use it:**

| File | What it does | How to use it |
|---|---|---|
| `revisar.py` ("review" in Spanish) | **Reviews the papers.** The main program: reads each paper with its data, redoes the analyses, writes the dossiers and the results page. | `python revisar.py --collection AI_Robotix_Hackathon_Papers --out outputs` |
| `demo.py` | **Opens the demo page** in the browser: upload papers, pick the model, press one button, see the results. It runs `revisar.py` underneath. | `python demo.py` |
| `Iniciar_demo.bat` ("start demo") | The same as `demo.py`, with a **double-click on Windows**. The first time it installs everything, Python included if missing. | double-click |

**The rest:**

| File or folder | What it is |
|---|---|
| `reviewer/` | the reviewer's code, one file per task (detail below) |
| `resultados/` ("results") | the measured numbers of every test: time, cost, labels and errors found by each model |
| `evaluation/` | the planted-error test: the errors we planted in copies of the papers and the script that scores a run |
| `tests/` | 40 automatic tests that need no key, no data and no internet: `python tests/test_offline.py` |
| `notebooks/` | the same review from a Kaggle or Colab notebook |
| `docs/` | the write-up (English and Spanish) and the technical documentation |
| `requirements.txt` | the libraries `pip install -r requirements.txt` installs |
| `Dockerfile`, `.dockerignore` | optional: to run it inside a Docker container |
| `LICENSE` | MIT licence: free to use and modify |
| `.gitignore`, `.gitattributes` | Git settings (what is not uploaded, line endings); nothing to change |

## How to try it

First, download the competition papers. They are not in this repository, because the rules do not allow
redistributing them: go to the [competition data page](https://www.kaggle.com/competitions/ai-robotix-hackathon/data), accept the rules and download the file.

### Option A: Windows, double-click (the easiest)

1. Download this project with the green **Code → Download ZIP** button and unzip it.
2. Unzip the competition papers **inside the project folder**. You should get a folder
   `AI_Robotix_Hackathon_Papers` next to `Iniciar_demo.bat`.
3. Double-click **`Iniciar_demo.bat`**. The first time it installs everything by itself, **Python too if it is
   missing** (5 to 10 minutes, needs internet). Then the Provenance page opens in your browser. Later runs open
   it directly.
4. Click **Upload papers** and pick the engine for the key you have. When you pick it, paste your key in the box
   that appears:
   * **Claude Haiku 5.5** (Anthropic key, recommended): the 5 papers in about 2 minutes for about $0.22.
   * **GPT-6 Luna** (OpenAI key): about $0.16.
   * **Gemini 3.5 Flash** (Google key): about $1.50.
   * **Check only**: free, no key. Reads every file and runs the numeric checks.

   Click **Run the review**. Each paper appears on the page as soon as it is done.

To open the page again another day, double-click `Iniciar_demo.bat` again.

### Option B: from the terminal (Windows, Mac or Linux)

You need Python 3.11, 3.12, 3.13 or 3.14 (3.12 recommended).

**1. Download and install**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
python -m venv .venv
```

Activate the environment. On Windows: `.venv\Scripts\activate`. On Mac or Linux: `source .venv/bin/activate`. Then:

```bash
pip install -r requirements.txt
```

**2. Put the papers** of the competition inside the project folder, in `AI_Robotix_Hackathon_Papers`.

**3. Free test, no key** (20 seconds):

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --check
```

**4. Set one key**, from any of these three providers:

| Provider | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recommended) | `export ANTHROPIC_API_KEY=your_key` | `$env:ANTHROPIC_API_KEY="your_key"` |
| GPT | `export OPENAI_API_KEY=your_key` | `$env:OPENAI_API_KEY="your_key"` |
| Gemini | `export GEMINI_API_KEY=your_key` | `$env:GEMINI_API_KEY="your_key"` |

**5. Run the review** (2 minutes and about $0.22 for 5 papers with Claude):

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers
```

**6. See the results:** open `outputs/index.html` in a browser, or run `python demo.py` for the Provenance page.
Click any citation to see the quote highlighted in the PDF, the cell in the table, or the line of the script.
`outputs/` also holds each paper's dossier (`<paper>/dossier.md`), the collection summary (`collection_summary.md`)
and the time and cost (`run_report.json`).

### See the results with no key and no cost

The Kaggle submission has our recorded run attached (`Provenance_recorded_run.zip`). Unzip it inside the project
folder and run:

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --replay recorded_run
```

In 40 seconds, with no key, it repeats the whole review from the recorded model replies and writes the results page
to `outputs/`. To look up every citation again, with no model at all:

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --audit
```

If you installed with option A, open a terminal in the project folder and type `.venv\Scripts\python` instead of
`python`.

### Option C: on Kaggle, nothing to install

Open [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb) in a competition notebook, which already
has the papers. Save your key in *Add-ons → Secrets* and run all cells. It also works on Colab.

## Why Claude Haiku and not a bigger model

Measured on the 8 planted errors (4 papers), every model we tried finds them all: Haiku 5.5 8/8 for **$0.18–0.21**
(7/8 in one of four runs), Sonnet 5.5 8/8 for $2.88, Opus 5.5 8/8 for $6.51, GPT-6 Luna 8/8 for $0.15, Gemini 3.5
Flash 8/8 for $1.20. A bigger model costs 14–33× more for no measured gain, and as a second referee it did worse
(Sonnet and Opus each dropped one real error, 7/8). The recommendation itself follows deterministic rules, not the
model. `--preset max` and `--provider openai|gemini` are there for anyone who wants another model.

**Every number of every test** (each model, each run, each planted error) is in [`resultados/`](resultados/README.md).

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

## Inside the code

```
revisar.py             command-line entry point (what the judges run)
demo.py                optional demo page: the same pipeline, started from the browser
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
resultados/            measured numbers of every test: time, cost, labels, citations, planted errors found by each model
evaluation/            planted-error test: sets v1–v3, plant_errors.py (makes the copies), score_planted.py (scores a run)
docs/                  write-ups (WRITEUP.md English, WRITEUP_es.md Spanish), TECHNICAL.md (technical documentation)
```

The system accepts papers from any field in the starter folder layout. It reads PDF, CSV/TSV, Excel, ODS, Stata,
SPSS, Parquet/Feather, R data, Word, JSON/text and code files, and ZIP archives. Papers are reviewed in parallel
(up to 8; `--workers` changes this). The model has no web search or retrieval tool.

## If something goes wrong

* **The double-click opens nothing or closes at once:** open a terminal in the folder and type
  `Iniciar_demo.bat` to see the error. The usual cause is no internet the first time.
* **It cannot find the papers:** the folder must be called `AI_Robotix_Hackathon_Papers` and sit next to
  `Iniciar_demo.bat`, with one subfolder per paper. You can also drag it onto the page.
* **The browser does not open by itself:** go to `http://127.0.0.1:8770`.
* **The provider rejects the key or has no credit:** check the key and credit on the provider's site, or pick
  another engine. "Check only" works without a key.
* **You want to see the results without paying:** replay the recorded run (section "See the results with no key and no cost").

## Security

* The Python code the model writes runs in a **separate process**, with the paper's folder as its only input and
  a 180 s limit per calculation; it is refused if it tries to use the network, start other programs or delete files.
* This is not an operating-system sandbox: for papers of unknown origin, run it in a virtual machine or with Docker
  (`Dockerfile`).
* Keys are read from the environment or the page and are **never written** to disk or to the results.

## Known limits

* **Detection vs labels:** all 8 planted errors are detected, but only 5 of 8 change their claim's label, because
  the error hunt runs before the claims exist.
* **Run-to-run variation:** one of four runs found 7 of 8, and claim counts move by one or two. That is why
  `--replay` exists: it repeats one review exactly.
* **Our own planted errors:** we designed them; other kinds of error may be found less often.

Details, with the documented failure, are in the [write-up](docs/WRITEUP.md).

## Credits

Provenance uses these open-source libraries: PyMuPDF (PDF), pandas, NumPy, SciPy, statsmodels, scikit-learn and
lifelines (calculations), openpyxl and xlrd (Excel), pyreadr and pyreadstat (R, SPSS and Stata), pyarrow (Parquet)
and the official Anthropic, OpenAI and Google SDKs. The competition papers are not in this repository. MIT licence.

## Documentation

* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): design, pipeline, setup options, all results, the documented failure, run
  details, rules compliance, dependencies.
* [`docs/WRITEUP.md`](docs/WRITEUP.md): the competition write-up.
