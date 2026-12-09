# Provenance — a traceable paper reviewer

**English** · [**Español**](#versión-en-español)

*AI Robotix Hackathon entry.* Provenance reads each paper in a collection together with its supplements, data and
code. It **re-runs the analyses it can** in an isolated Python sandbox and labels every main claim **Verified**,
**Contradicted** or **Cannot be assessed**. It writes one review dossier per paper plus a collection summary.

**Every finding points to a verbatim quote that code has found in the cited file**: paper ID + file + PDF page +
section, or data sheet + cell, or reproduction script + line. A quote that cannot be found is removed, never shown.

| Results on the starter collection (final run) | |
|---|---|
| Papers / main claims | 5 papers, 28 claims: **15 Verified · 7 Contradicted · 6 Cannot be assessed** |
| Citations | **358 verified** verbatim in the dossiers; 4 that did not verify were removed automatically |
| Planted-error test (8 hard errors) | **8/8** found with the final code; 7/8 in the validation run before it ([section 4](#4-results)) |
| Time and cost | **2 minutes and $0.22 for all 5 papers** (≈ $0.045 per paper), Claude Haiku 5.5; with the final code **86 s per paper** on average, ≈ $0.055 |

**Why 7 of 28 and not 28 of 28?** *Contradicted* means the paper's own materials hold evidence against that claim. In
published, peer-reviewed papers most claims hold. A reviewer that contradicted every claim would be wrong, not
strict. Accuracy is measured by the planted-error test.

---

## Quick start (about 3 minutes)

Python 3.10 or newer.

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**1. Check the papers without a key (free, about 20 s).** This reads every PDF and data file and runs the numeric
checks, with no model calls:

```bash
python run_review.py --collection path/to/AI_Robotix_Hackathon_Papers --check
```

**2. Run the review.** The key is read from the environment only. It is never written to disk or logged.

```bash
export ANTHROPIC_API_KEY=sk-ant-...        # Windows PowerShell:  $env:ANTHROPIC_API_KEY="sk-ant-..."
python run_review.py --collection path/to/AI_Robotix_Hackathon_Papers --out outputs/run1
```

No Claude key? Set `OPENAI_API_KEY` (GPT-6 Luna) or `GEMINI_API_KEY` (Gemini 3.5 Flash) instead: with one key set,
that provider is used. GPT-6 Luna found the same 8 of 8 planted errors (section 4).

**3. Read the results.**

* `outputs/run1/index.html`: an offline page. Click any citation to open the cited PDF page with the quote
  highlighted, or the table cell or script line. Each paper also has an **Annotated PDF** view, with the review's
  notes in the margin beside the passages they cite.
* `outputs/run1/<paper_id>/dossier.md`: the review dossier, one per paper.
* `outputs/run1/collection_summary.md`: the collection summary.
* `outputs/run1/run_report.json`: time, tokens and cost per paper, and the SHA-256 of every input file.
* `outputs/run1/model_responses.json.gz`: every model reply of the run (see step 4).

**4. Check it yourself, without a key and at no cost.**

```bash
# re-check every citation, word for word, in its file and on its page, and the input files against their SHA-256
python run_review.py --collection path/to/AI_Robotix_Hackathon_Papers --out outputs/run1 --audit

# run the whole review again from the recorded model replies: same settings, same dossiers, no model call
python run_review.py --collection path/to/AI_Robotix_Hackathon_Papers --replay outputs/run1 --out outputs/run1_again
```

The audit calls no model: on our submitted run it found all 366 citations again (362 word for word, 4 after
normalising hyphens and line breaks). A replay reads the files, runs the Python re-analyses in the sandbox, searches
every citation and applies every rule for real; only the model replies come from the recording, looked up by a
SHA-256 of each request. Our recorded run of the starter collection (GPT-6 Luna, 61 replies) replays in 40 s with
all 5 dossiers and the summary identical. The recording quotes the papers, so it is not in this repository (the
competition data must not be redistributed); it is attached to the submission.

`--collection` also accepts a single paper folder, or a folder holding just a PDF.

**On Kaggle, Colab or Jupyter:** open [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb). It
installs the code, finds the papers (on Kaggle, the first input folder with PDFs), runs the free check and the
review, and shows the summary and the dossiers. The key comes from the notebook's *Secrets* as `ANTHROPIC_API_KEY`,
`OPENAI_API_KEY` or `GEMINI_API_KEY`.

## Or use the demo page

```bash
python launcher.py            # Windows: double-click Iniciar_demo.bat
```

This opens `http://127.0.0.1:8770`, a page served only to this computer. It shows an introduction, then the latest
review. To review new papers:

1. Press **Upload papers** and drop a paper's PDF, a paper folder, or a folder of papers. You can also click to choose a folder, or choose one or more PDFs.
2. Pick the engine: **Claude Haiku 5.5** (paste the key; it stays in memory only while the page is open) or
   **Check only** (free, no model).
3. Press **Run the review**. Each paper appears as soon as its review is done.

The page switches between English and Spanish (**EN / ES**). The language of the page is the language of the
dossiers it starts. `python launcher.py --key-file <file>` reads the key from a file when a run starts, so it never
has to be typed or shown.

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
  llm.py, gemini_llm.py  model clients (Anthropic by default; Gemini as an alternative)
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
benchmarks/            planted-error sets v1–v3 (what is changed in which paper, and what a reviewer should say)
tools/                 plant errors, score a run, summarise a run, run the full API validation
docs/                  write-up (English and Spanish)
```

The system accepts papers from any field in the starter folder layout. It reads PDF, CSV/TSV, Excel, ODS, Stata,
SPSS, Parquet/Feather, R data, Word, JSON/text and code files, and ZIP archives. Papers are reviewed in parallel
(up to 8; `--workers` changes this). The model has no web search or retrieval tool.

---

## Versión en español

*Proyecto para el AI Robotix Hackathon.* Provenance lee cada artículo de una colección junto con sus suplementos,
datos y código. **Vuelve a correr los análisis que puede** en un entorno de Python aislado y califica cada afirmación
principal como **Verificada**, **Contradicha** o **No evaluable**. Escribe un dossier de revisión por artículo y un
resumen de la colección.

**Cada hallazgo apunta a una cita literal que el código encontró en el archivo citado**: ID del artículo + archivo +
página del PDF + sección, o hoja de datos + celda, o script de reproducción + línea. Una cita que no se encuentra se
elimina; nunca se muestra.

| Resultados en la colección inicial (ejecución final) | |
|---|---|
| Artículos / afirmaciones principales | 5 artículos, 28 afirmaciones: **15 Verificadas · 7 Contradichas · 6 No evaluables** |
| Citas | **358 verificadas** palabra por palabra en los dossiers; las 4 que no se verificaron se eliminaron solas |
| Prueba de errores sembrados (8 errores difíciles) | **8/8** con el código final; 7/8 en la validación anterior ([sección 4](#4-results)) |
| Tiempo y costo | **2 minutos y $0.22 por los 5 artículos** (≈ $0.045 por artículo), Claude Haiku 5.5; con el código final **86 s por artículo** de media, ≈ $0.055 |

**¿Por qué 7 de 28 y no 28 de 28?** «Contradicha» significa que los propios materiales del artículo tienen pruebas en
contra de esa afirmación. En artículos publicados y revisados, la mayoría de las afirmaciones se sostienen. Un
revisor que contradice todo no es estricto: se equivoca. La medida de acierto es la prueba de errores sembrados.

### Inicio rápido (unos 3 minutos)

Python 3.10 o más reciente.

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**1. Comprobar los artículos sin clave (gratis, unos 20 s).** Lee cada PDF y archivo de datos y corre los chequeos
numéricos, sin llamar a ningún modelo:

```bash
python run_review.py --collection ruta/a/AI_Robotix_Hackathon_Papers --check
```

**2. Hacer la revisión.** La clave se lee solo del entorno; nunca se escribe en disco ni en los registros.

```bash
export ANTHROPIC_API_KEY=sk-ant-...        # Windows PowerShell:  $env:ANTHROPIC_API_KEY="sk-ant-..."
python run_review.py --collection ruta/a/AI_Robotix_Hackathon_Papers --out outputs/run1
```

¿Sin clave de Claude? Define `OPENAI_API_KEY` (GPT-6 Luna) o `GEMINI_API_KEY` (Gemini 3.5 Flash): con una sola
clave definida, se usa ese proveedor. GPT-6 Luna detectó los mismos 8 de 8 errores sembrados (sección 4).

Añade `--lang es` para que los dossiers salgan en español.

**3. Ver los resultados.**

* `outputs/run1/index.html`: una página que funciona sin internet. Un clic en cualquier cita abre la página del PDF
  con la frase resaltada, o la celda de la tabla, o la línea del script. Cada artículo tiene además la vista
  **PDF anotado**, con las notas de la revisión en el margen junto a los pasajes que citan.
* `outputs/run1/<paper_id>/dossier.md`: el dossier de revisión, uno por artículo.
* `outputs/run1/collection_summary.md`: el resumen de la colección.
* `outputs/run1/run_report.json`: tiempo, tokens y costo por artículo, y el SHA-256 de cada archivo de entrada.
* `outputs/run1/model_responses.json.gz`: todas las respuestas del modelo en esa ejecución (ver el paso 4).

**4. Compruébalo tú, sin clave y sin costo.**

```bash
# vuelve a buscar cada cita, palabra por palabra, en su archivo y en su página, y compara los archivos con su SHA-256
python run_review.py --collection ruta/a/AI_Robotix_Hackathon_Papers --out outputs/run1 --audit

# repite la revisión entera con las respuestas grabadas: mismos ajustes, mismos dossiers, ninguna llamada a un modelo
python run_review.py --collection ruta/a/AI_Robotix_Hackathon_Papers --replay outputs/run1 --out outputs/run1_otra
```

La auditoría no llama a ningún modelo: en nuestra ejecución entregada volvió a encontrar las 366 citas (362 palabra
por palabra y 4 tras normalizar guiones y saltos de línea). La repetición lee los archivos, ejecuta los reanálisis en
Python, busca cada cita y aplica cada regla de verdad; solo las respuestas del modelo salen de la grabación, buscadas
por el SHA-256 de cada petición. Nuestra ejecución grabada de la colección inicial (GPT-6 Luna, 61 respuestas) se
repite en 40 s con los 5 dossiers y el resumen idénticos. La grabación cita los artículos, así que no está en este
repositorio (los datos del concurso no se pueden redistribuir); va adjunta a la entrega.

`--collection` acepta también la carpeta de un solo artículo, o una carpeta con un PDF suelto.

**En Kaggle, Colab o Jupyter:** abre [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb).
Instala el código, encuentra los artículos (en Kaggle, la primera carpeta de entrada con PDF), hace la comprobación
gratis y la revisión, y muestra el resumen y los dossiers. La clave se toma de los *Secrets* del notebook como
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` o `GEMINI_API_KEY`.

### O usar la página de demo

```bash
python launcher.py            # Windows: doble clic en Iniciar_demo.bat
```

Abre `http://127.0.0.1:8770`, una página que solo ve este equipo. Muestra una introducción y luego la última
revisión. Para revisar artículos nuevos:

1. Pulsa **Subir artículos** y arrastra el PDF de un artículo, la carpeta de un artículo o una carpeta de artículos.
   También puedes hacer clic para elegir una carpeta, o elegir uno o varios PDF.
2. Elige el motor: **Claude Haiku 5.5** (pega la clave; solo queda en memoria mientras la página está abierta) o
   **Solo comprobación** (gratis, sin modelo).
3. Pulsa **Ejecutar revisión**. Cada artículo aparece en cuanto termina su revisión.

La página cambia entre español e inglés (**ES / EN**). El idioma de la página es el de los dossiers que genera.
`python launcher.py --key-file <archivo>` lee la clave de un archivo al empezar la revisión, así nunca se escribe ni
se muestra.

### Qué contiene un dossier

Las siete secciones requeridas, en este orden:

1. **Resumen** del artículo: diseño, muestra y fuentes de datos.
2. **Afirmaciones principales**, con lo que informa cada una.
3. **Comprobación de las pruebas**: cada afirmación con su etiqueta (**Verificada**, **Contradicha** o
   **No evaluable**), su confianza, el motivo y las pruebas citadas.
4. **Comprobación de datos y código**: qué se recalculó y coincidió, qué falló y qué no se pudo correr. Los scripts
   se guardan en `repro/`, y el dossier lista los recursos que cita el propio artículo.
5. **Huecos del informe**: problemas documentados, separados de la información que falta.
6. **Preguntas para los autores.**
7. **Recomendación**, con su confianza.

### Estructura del repositorio

| Carpeta o archivo | Qué es |
|---|---|
| `run_review.py` | el comando principal (el que corren los jueces) |
| `launcher.py`, `Iniciar_demo.bat` | la página de demo, opcional: el mismo proceso, lanzado desde el navegador |
| `reviewer/` | el revisor, un archivo por tarea: lectura (`ingest.py`), chequeos numéricos (`checks.py`), recursos citados (`resources.py`), el flujo de cada artículo (`pipeline.py`), clientes de modelos (`llm.py`), entorno aislado (`sandbox.py`), verificación de citas (`locate.py`), auditoría sin modelo (`audit.py`), grabar y repetir (`recording.py`), dossiers (`render.py`), resumen de colección (`collection.py`) y la página de resultados (`viewer.py`) |
| `tests/` | 40 tests sin clave, sin datos y sin red: `python tests/test_offline.py` |
| `notebooks/` | la misma ejecución desde un notebook (Kaggle, Colab, Jupyter) |
| `benchmarks/` | los conjuntos de errores sembrados v1–v3 |
| `tools/` | sembrar errores, puntuar una ejecución, resumirla y la validación completa con la API |
| `docs/` | el writeup en inglés y en español (`docs/WRITEUP_es.md` es la documentación técnica completa en español) |
| `Dockerfile`, `requirements.txt`, `LICENSE` | contenedor opcional, dependencias con versión fija, licencia MIT |

### Reglas de la competición

* **Las pruebas salen solo de la carpeta de cada artículo, más lo que el propio artículo cita** (reglas 5(a) y
  5(a)(ii)). El modelo no tiene búsqueda web, ni recuperación externa, ni red. El código encuentra los datos, el
  código y los materiales que nombra cada artículo, los lista en su dossier con la página verificada donde aparecen
  y, si la carpeta solo trae el PDF, descarga los públicos del archivo que cita el artículo (`--fetch-cited`;
  `off` lo desactiva). Nada busca evaluaciones de otras personas (regla 5(b)).
* **Modelos y proveedores declarados:** Anthropic `claude-haiku-5-5` (por defecto); Google Gemini como alternativa.
* **Sin claves en archivos:** se leen del entorno y nunca se escriben en los resultados.
* **Los datos de la competición no están en este repositorio** (`.gitignore` los excluye).
* **Sin edición a mano** de los resultados: los dossiers los escribe solo `run_review.py`.
* **Licencia MIT**, aprobada por la OSI y compatible con uso comercial.

La tabla completa de requisitos está en la [sección 7](#7-competition-rules-compliance).

---

## Technical details (English)

*The full technical documentation in Spanish is in [`docs/WRITEUP_es.md`](docs/WRITEUP_es.md).*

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
paper folder ──► 1. Ingest ──► 2. Deterministic checks ──┬─► 3. Claim extraction (LLM) ─────────────┐ claims handed to the
                                                          ├─► 4. Reproduction agent (LLM + Python) ◄─┘ agent in its 1st tool result
                                                          ├─► 4b. Error hunt: numbers (LLM)
                                                          └─► 4b. Error hunt: wording (LLM)          all four start at t = 0
                                                                       │
              every citation ──► 5. Citation verifier (+1 patch repair) ◄┘
                                                                       ▼
                                 6. Second referee (LLM) + calibration ──► 7. dossier.md / dossier.json
all dossiers ──► 8. Overlap detection (hashes, cohorts, accession IDs) + collection synthesis (LLM, verified cites)
```

| Step | Module | What it does |
|---|---|---|
| 1. Ingest | `reviewer/ingest.py` | PDF → text per page with detected section headings and figure/table captions (PyMuPDF). Stray text blocks are re-attached to the paragraph they sit in geometrically (text edited into a PDF is otherwise extracted out of its sentence). CSV/XLSX/XLS → per-sheet profiles with spreadsheet coordinates; `.rda` → R objects via `pyreadr`; code/text → line-numbered listings. Every file is hashed (SHA-256). |
| 2. Deterministic checks | `reviewer/checks.py` | Model-free recomputation from the text: `a/b (p%)` percentages, ratio estimates inside their 95% CI, log-scale CI symmetry (allowing for rounding), P value recomputed from a ratio CI, and *statcheck*-style χ²/t/F/z → P. Each hit already carries page + quote. **Leads for the model:** abstract numbers found nowhere else, small-table data values missing from the paper, and quantifiers that contradict a count in the same sentence. Also extracts cohort names and accession IDs (dbGaP, GEO, Synapse, …) for cross-paper overlap. |
| 3. Claim extraction | `reviewer/pipeline.py`, `prompts.EXTRACT_TASK` | Runs **concurrently** with the reproduction agent: the agent starts re-running the key analyses at once, and the extracted claims (with their ids) are handed to it in its first tool result (`llm.Claude.agent(late_context=…)`). One structured-output call: ≤150-word summary, design/sample, 4–8 main claims with reported numbers, which supplied files can test each claim, what any correction/erratum changes. |
| 4. Reproduction agent | `reviewer/gemini_llm.py` / `llm.py`, `reviewer/sandbox.py` | Tool loop with a single tool, `run_python`. The model loads the data files, recomputes counts, percentages, CIs, tests, model metrics…; prints `REPORTED x / REPRODUCED y / MATCH`. Each call is saved as `repro/step_NN.py` + `step_NN.out.txt`, runs in an isolated process (`python -I`, timeout, no network, no API keys in its environment). When no data are supplied it still recomputes what the printed numbers allow (e.g. tests from 2×2 tables). When its checks are done it replies DONE; the review is then requested in one separate call with the JSON schema enforced by the API (constrained decoding), so the answer is always valid JSON. |
| 4b. Error hunt | `prompts.HUNT_TASK`, `prompts.HUNT_FOCI`, `pipeline.review_paper` | A second, independent reading starts **as soon as the paper is ingested**, in parallel with claim extraction and the reproduction agent, so it adds no wall-clock time. It is split into two short focused calls that run concurrently (numbers: same quantity with different values, totals, estimate/CI/P, data vs text; wording: a number contradicting its own sentence or units, causal or "nearly all" overclaims, sentences that contradict each other): two short generations finish sooner than one long one. It only proof-reads the paper against an error checklist (same quantity with different values, totals, estimate/CI/P, a number contradicting its own sentence or units, data vs text, causal or "nearly all" overclaims, sentences that contradict each other). Its problems are citation-verified and merged; the second-referee step removes duplicates. This "union of two readings" is what moved hard-plant recall from 7/8 to 8/8 (section 4). |
| 5. Citation verifier | `reviewer/locate.py` | For PDFs: normalised (ligatures, dashes, hyphenation, case, whitespace) exact search, then 12-char shingle coverage ≥ 75 % on one page; page and section are rewritten from the match; figure/table labels not present in the document are flagged. For tables: the quoted value must be in a cell, or all quoted numbers (rounded to the quoted precision) and words must be on one row → `sheet 'Table S6', cell D45`. For code/outputs: exact line → `lines 12-14`. Failures (and findings with no citation) are sent back to the model once; it returns only a small patch — replacement citations per location — instead of the whole answer again, and only the replacements that verify are added. |
| 6. Verification + calibration | `pipeline.verify_problems`, `pipeline._postprocess`, `pipeline.calibrate_recommendation` | An independent second-referee call re-reads every documented problem with its cited evidence: *confirmed* (severity re-graded), *overstated* (lowered) or *not shown* (dropped). A verdict left without verifiable evidence → *Cannot be assessed* (Low). Problems and data checks without a surviving citation are dropped. Every claim gets an evaluation. The recommendation cannot contradict the review's own findings: a critical problem or an unsupported primary claim → at least *Major revision*; a major problem, any unsupported claim or a failed reproduction → at least *Minor revision*; ≥ 1/3 of claims not assessable → confidence at most *Medium*. **Ceiling:** *Major revision* or *Reject* needs strong evidence — a critical problem, a primary claim labelled Contradicted, or a failed reproduction of a primary claim; otherwise the recommendation is lowered to *Minor revision* (on 141 saved reviews the model chose *Major revision* for 86% of the unmodified papers and 96% of the planted copies; with the ceiling 66% vs 93%). A claim cannot stay *Supported* when the review itself documents a major/critical problem with it or a failed reproduction of it (→ *Partially supported*). **Rubric labels** (`pipeline.assign_rubric_labels`): every claim gets one of the three judging labels, deterministically from the four-level verdict — Supported → **Verified**, Not supported → **Contradicted**, Cannot be assessed → **Cannot be assessed**; *Partially supported* → **Contradicted** only when something directly contradicts the claim (evidence marked *contradicts*, a failed reproduction of it, or a critical problem tied to it), otherwise **Verified** with the caveat stated. With `--link-claims` the second referee also ties each problem to the claims it bears on and says whether it contradicts one, so error-hunt findings can change a label (off by default until benchmarked). Every adjustment is written into the dossier. |
| 7. Dossier | `reviewer/render.py` | Summary · Main claims · Evidence check (rubric label, finer verdict, confidence, basis of the label, cited evidence) · Data and code check (verified / failed / not run) · Reporting gaps (documented problems **separate from** missing information) · Questions for the authors · Recommendation with confidence. Also `dossier.json`, `citation_audit.json` and `repro/`. |
| 8. Collection | `reviewer/collection.py` | Deterministic overlaps (identical file hashes, shared cohort names, accession IDs — each with the page and sentence where every paper mentions it) + one synthesis call: conflicting findings, studies sharing data, common weaknesses, further evidence needed. Every item must carry citations, which are verified against each paper's own files; items left without a verified citation are dropped (and logged). |

A main PDF with little or no text layer (a scanned paper; no OCR is applied) is flagged at the top of its dossier,
and by `--check`.

Robustness: every paper always gets a dossier — if anything fails, a fallback dossier is written with all claims
*Cannot be assessed* and the error recorded (a missing dossier zeroes the whole collection). This also holds for
unusual folders (all tested offline): a paper supplied as Word or HTML instead of a PDF (that document becomes the
paper's text, and citations to it are verified line by line), a PDF that cannot be opened (reported; the next
readable PDF becomes the main paper), a folder with only data, and an empty folder (a dossier saying so, without
any model call). A wrong key or model name stops the run at once with a clear message (a free token-count call),
instead of producing fallback dossiers.

## 3. Setup and run

Requirements: Python ≥ 3.10.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Anthropic (default provider, model claude-haiku-5-5)
export ANTHROPIC_API_KEY=...         # PowerShell: $env:ANTHROPIC_API_KEY="..."
python run_review.py --collection /path/to/collection --out outputs
```

`--collection` may also be **a single paper folder** (its PDF at the top level). The collection folder contains one
sub-folder per paper; every sub-folder is a paper, with or without a PDF (hidden folders such as `.git` or `__MACOSX`
are skipped, and so is `--out` if it lies inside the collection). Any PDF named `paper.pdf`, otherwise the largest
top-level PDF, is the main paper; other PDFs are supplements; without a readable PDF, the largest Word, HTML,
Markdown or text document is the paper's text; every other file is treated as data/code/documentation.

Useful options:

| Option | Default | |
|---|---|---|
| `--provider anthropic\|openai\|gemini\|local` | `anthropic` if `ANTHROPIC_API_KEY` is set, else `openai` if `OPENAI_API_KEY` is set, else `gemini` | `local`: a model served by [Ollama](https://ollama.com) on this machine through its Messages-API endpoint (`$OLLAMA_URL`, default `http://localhost:11434`), no key, one paper at a time. For offline testing only: much slower and weaker than Claude (section 4). The model needs a context of at least 32k tokens (`OLLAMA_CONTEXT_LENGTH=32768`, or a Modelfile with `PARAMETER num_ctx 32768`) |
| `--model` | `claude-haiku-5-5` / `gpt-6-luna` / `gemini-3.5-flash` / `qwen3.5:4b` | |
| `--hunt-model` | `same` | model of the independent error hunt; `off` disables it; `numbers=M1,wording=M2` sets a model per hunt call |
| `--hunt-effort` / `--hunt-items` | `medium` / 8 | thinking level of the error hunt / max problems per hunt call |
| `--preset max` | off | all three Claude models: Haiku for extraction, the reproduction agent and the numeric hunt; **Sonnet** for the wording hunt; **Opus** as second referee and collection editor (section 4) |
| `--verify-model` / `--collection-model` | `--model` | stage-specific models (cascade), e.g. a larger model only for the second-referee check |
| `--fallbacks m1 m2 …` | built-in chain | Gemini models used when a model's quota is exhausted |
| `--workers` | all papers (max 8) | papers reviewed in parallel |
| `--max-steps` | 8 | Python executions per paper |
| `--fetch-cited auto\|all\|off` | `auto` | download the public data and code a paper itself cites when its folder holds only its PDF (section 7) |
| `--link-claims` | off | the second referee ties each problem to the claims it bears on (error-hunt findings can then change a claim's label); not yet benchmarked |
| `--papers a b` | all | review a subset |
| `--lang en\|es` | `en` (or `$REVIEW_LANG`) | language of the dossiers' text. `es` writes every free-text field (summary, problems, questions, rationale, collection summary) in Spanish; quotes stay verbatim in the language of the source, and file names, labels and schema values are unchanged |
| `--check` | off | offline pre-flight: what can be read in each paper folder; no API key, no model calls |
| `--effort` / `--step-effort` / `--extract-effort` / `--collection-effort` | `medium` / `low` / `low` / `low` | thinking level for the final review / for the intermediate script-writing steps / for claim extraction / for the collection summary |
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
Add `?lang=en` or `?lang=es` to its address to pick the language (the switch at the top remembers the choice).

**Demo launcher.** `python launcher.py [--collection <folder>] [--key-file <file>] [--port 8770]` serves one page on
`127.0.0.1`: the viewer, showing the latest run of the collection, with a **New review** button that runs
`run_review.py` on the papers ticked. While it runs, the same page is the run: its log is streamed, each paper's
four stages advance under the chart, the time and the cost tick, and each dossier is poured into the charts and the
tabs as soon as it is written (the page's data is rebuilt from the run folder). Engines: Claude Haiku (needs the
key), a local Ollama model (free, slow), or `--check` (free, no model). Each run gets its own folder,
`outputs/demo_<date-time>`; earlier runs are listed in the New review panel and open in place. The language of the
page is the language of the dossiers it starts (`--lang es` or `en`).

Offline tests (no key, no data, no network): `python tests/test_offline.py` (40 tests). See the repository
layout at the top for where each part of the code lives.

To measure recall on planted errors: `python tools/plant_errors.py --src <collection> --dst <copy> --spec benchmarks/planted_v2.json`,
run the reviewer on the copy, then `python tools/score_planted.py --out <run> --key <copy>/../planted_answer_key.json`.
The scorer reports, for each planted error, whether it was detected and whether the claim the review ties it to is
labelled *Contradicted* (the rubric's label). `python tools/summarize_run.py <run>` prints time, cost, labels,
recommendations, citations and any error of a finished run; `bash tools/validate_api.sh` runs the offline tests, the
v3 planted set (scored) and the starter collection with the final settings in one command.

## 4. Results

### Planted-error test (recall)

`benchmarks/planted_v1.json` plants five errors into copies of two papers — the kind judges plant: a changed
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

### Planted-error benchmarks v2 and v3

Three planted sets, all built with `tools/plant_errors.py`, which edits copies of the starter papers by
redaction plus re-insertion, as an editor would:

* **v2** (`benchmarks/planted_v2.json`, 8 errors, 4 papers). Number errors: an abstract value that disagrees
  with a table or data, a data file that disagrees with a figure legend, a CI that contradicts its P value,
  "nearly all" with 5 of 16, an abstract P 0.11 → 0.011, and an abstract denominator 812 → 182.
* **v3** (`benchmarks/planted_v3.json`, 8 *harder* errors, 4 papers, Mathys included). None of these is flagged
  by our deterministic checks:
  * a Results percentage that disagrees with the Discussion;
  * a sample size changed in one sentence;
  * **causal language** ("caused") for an observational association;
  * the **wrong category** named (liver instead of breast as the lowest-sensitivity cancer);
  * a mean age that **contradicts "younger"** in the same sentence;
  * a **unit error** (3.8 *months* instead of years) that reverses "improved prognosis";
  * **significance claimed with P = 0.37**;
  * a sentence (females "upregulation") that **contradicts the next sentence**.

`tools/score_planted.py` matches each plant by its planted value (or a regex for wording plants). It reports the
severity each detection received, and every *major/critical* problem that matches no plant. We read those by
hand as false-positive candidates.

**Final configuration** (the default: Claude Haiku 5.5 for every stage, effort medium/low, parallel error hunt):

| Benchmark | Recall | Graded major+ | Wall-clock | Cost |
|---|---|---|---|---|
| v2 (8 number errors) | **8 / 8** | 8 / 8 | 155 s | $0.12 |
| v3 (8 hard errors) | **8 / 8** | 8 / 8 | 233 s | $0.12 |
| v3, final validation run of the submitted code (Dec 9) | **7 / 8** (missed H8) | 7 / 7 | 116 s | $0.19 |

Results vary a little from run to run with the same model and settings. H8 (a sentence that contradicts the next
one) is the plant that single runs sometimes miss.

**Each Claude model as the main model** (v3, every stage on that model, same code: the two-phase agent with the
strict final answer; runs one after another on Dec 7, 2026):

| Main model | v3 recall | Wall-clock (4 papers + summary) | Per paper | Cost / collection | Cost / paper | Python steps (all papers) |
|---|---|---|---|---|---|---|
| **Haiku 5.5** (default) | **8 / 8** | 134 s | 102–126 s | **$0.22** | $0.04–0.08 | 7 |
| Sonnet 5.5 | 8 / 8 | **94 s** | **42–81 s** | $2.88 | $0.46–1.38 | 4 |
| Opus 5.5 | 8 / 8 | 185 s | 73–166 s | $6.51 | $1.01–3.18 | 10 |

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

All three Claude models find every planted error, so the default stays Haiku: 13× cheaper than Sonnet and 30×
cheaper than Opus. Sonnet is faster only because it writes about 4× fewer output tokens (11 k vs 43 k per paper, thinking
included) and runs fewer reproduction steps. Two findings from the per-stage accounting in `run_report.json`:

* On two of four papers Haiku wrote the whole review in the tool phase, where it should only reply DONE, then wrote
  it again under the strict schema: about 10 k extra output tokens and 20–40 s. The output format is now described
  only in the final request, not in the task the agent works from.
* The four calls that start together cannot share one cache entry: the agent has a tool list and extraction has
  its own output schema, both part of the cached prefix. Only the two error-hunt calls share an identical prefix;
  the second now starts once the first has begun responding, so it reads the paper from the cache instead of
  writing it again (`pipeline._start_hunts`). On Sonnet that is about $0.06 of the $0.07 the second hunt call
  cost; on Haiku about $0.003 per paper. Not yet re-measured on the API.

**Rubric labels on the same outputs.** Applying `pipeline.assign_rubric_labels` to the saved v3 dossiers
(`tools/score_planted.py` does this for dossiers written before the labels existed), the claim tied to the planted
error is labelled **Contradicted** for 5 of 8 errors with Haiku (H1, H2 Meigs; H4 Cohen; H5, H6 Parsons), 6 of 8
with Opus (the same plus H7) and 4 of 8 with Sonnet. H3 (causal wording) and H8 (a sentence contradicting the next)
are found by every model but tied to no claim: the error hunt that finds them runs before the claims exist, which
is what `--link-claims` addresses. Our first mapping (*Partially supported* → Contradicted whenever a major
problem was tied to the claim) over-called: on the unmodified starter papers it labelled *"IDH1 mutations are
associated with younger age"* Contradicted because of a survival-analysis denominator problem. The final rule
requires a direct contradiction (see step 6) and removes those cases.

**How we got there: model and configuration search.** One run each; v2 has 4 papers, v3 has 4 papers.

| Configuration | v2 recall | v3 recall | Wall-clock | Cost / collection |
|---|---|---|---|---|
| Haiku 5.5, effort high/medium, no hunt | 8/8 (two runs) | – | 293–346 s | $0.14–0.15 |
| Haiku 5.5, effort medium/low, no hunt | 8/8 | 7/8 (missed H8) | 137 s / 236 s | $0.08 / $0.10 |
| Haiku 5.5, effort low everywhere, no hunt | 8/8 | 7/8 (missed H8) | 113 s / 244 s | $0.06 / $0.11 |
| Haiku 5.5, high effort only for the final review | 8/8 | – | 214 s | $0.13 |
| **Haiku 5.5 + parallel Haiku error hunt (default)** | **8/8** | **8/8** | 155 s / 233 s | **$0.12 / $0.12** |
| Haiku 5.5 + **Sonnet 5.5** error hunt and verifier | – | 7/8 (Sonnet's stricter verifier dropped H3) | 263 s | $0.71 |
| Sonnet 5.5 alone (Parsons only) | 3/3 | – | 87 s / paper | $0.33 / paper |
| `gemini-3.5-flash-lite` (free tier) | 7/8 | – | 366 s | $0 (≈ $0.28 paid) |
| `gemini-3.1-flash-lite`, first code version | 6/8 | – | 1 502 s | $0 |

What we learned:

* **A second, independent reading beats a bigger model.** Adding a parallel error-hunt call with a different
  prompt (same cheap model) fixed the one miss that every single-pass configuration had. It costs about $0.01
  per paper and no wall-clock time. Using Sonnet for that call and for verification cost 6× more and scored
  lower: the stronger verifier was more conservative and threw out a real problem.
* **Thinking effort is mostly wasted on extraction.** At high effort, claim extraction spent about 2 minutes and
  29 k output tokens per paper. At medium it takes about 10 s with the same recall.
* Some unmatched problems are real issues in the original papers: the Strittmatter Z = 2.44 cannot be reproduced
  from the reported frequencies, and Cohen's 47 % two-mutation figure is about 27 % in Table S2 (found in only one
  of nine Haiku runs). Others are false alarms on sound papers: 60 alleles read as 60 patients, two analyses of
  different sample sets read as a conflict, a documented exclusion read as a missing sample. The judgment rules in
  `prompts.py` now name these cases, and a "failed" check must cite one of the reviewer's own re-computations.
* Gemma 4 (`503 high demand`) could not be benchmarked; `gemini-4-hydrogen` costs about $0.60 per paper, so
  Gemini 3.5 Flash (8 / 8 on v3) is the Gemini default.
* **Local models.** `qwen3:8b` via Ollama on an 8 GB RTX 4060 Ti took 652 s for claim extraction alone (31 % of
  the model ran on the CPU), roughly two hours per paper. Its output was usable (9 of 10 citations verified),
  but judges would need the same GPU, so local models are not a supported provider.

Techniques adopted from published error-detection and reproduction work:

* **Cross-document number leads** (`checks.number_audit`): every abstract number must occur elsewhere, and every
  small-table data value must occur in the paper. Mismatches go to the model as leads with exact locations.
* **Quantifier-vs-count leads** (`checks.quantifier_leads`): "nearly all"/"most" followed by a count `a of n`
  that does not support it. These fire on the planted copy and never on the five unmodified papers.
* **An error-type checklist** in the prompts (inconsistent values, totals, estimate/CI/P, direction and units,
  data vs text, overclaims, contradictions, errata).
* **Union of two independent readings** (reproduction agent plus error hunt), then a **verifier**
  (`pipeline.verify_problems`). The verifier confirms, downgrades, or drops (not shown / duplicate) each problem
  from its verified quotes alone. This is the main defence against false positives.
* **Mandatory re-analysis** in a sandbox, with the rule "rule out your own mistake first" (units, denominators,
  rounding, one- vs two-sided tests) before reporting a mismatch.

### Starter collection (final run of the submitted code)

`python run_review.py --collection AI_Robotix_Hackathon_Papers --out outputs/final`, using the defaults (Dec 9, 2026).
Outputs are not committed, because they quote competition data. The command reproduces them.

| Paper | Labels (Verified / Contradicted / Cannot be assessed) | Documented problems | Reproduction (verified / failed / not run) | Recommendation | Citations kept / rejected | Time | Cost |
|---|---|---|---|---|---|---|---|
| 01 Meigs 2008 | 6 / 0 / 0 | 5 major, 4 minor | 6 / 0 / 5 | Minor revision (Medium) | 74 / 2 | 111 s | $0.044 |
| 02 Cohen 2018 | 4 / 1 / 0 | 2 major, 4 minor | 5 / 1 / 4 | Minor revision (Medium) | 66 / 0 | 82 s | $0.033 |
| 03 Strittmatter 1993 | 2 / 1 / 2 | 2 major, 5 minor | 2 / 2 / 4 | Major revision (Medium) | 59 / 0 | 90 s | $0.027 |
| 04 Parsons 2008 | 2 / 3 / 1 | 5 major, 4 minor | 6 / 3 / 3 | Major revision (Medium) | 91 / 2 | 111 s | $0.044 |
| 05 Mathys 2019 | 1 / 2 / 3 | 6 major, 6 minor | 3 / 1 / 5 | Major revision (Medium) | 68 / 0 | 102 s | $0.073 |

**358 citations verified, 4 rejected and removed** in the dossiers, plus 11 verified in the collection summary.
**Whole collection: 120 s wall-clock, $0.225.** A Contradicted label means the supplied materials contain evidence
against the claim (a failed reproduction, a contradicting number, or a documented problem tied to it). 7 of 28 is
what a careful referee would expect from published papers: most claims hold, a few do not. A reviewer that
contradicted every claim would be wrong, not strict.

An earlier run of the same settings (Dec 8) kept 343 citations and rejected none, in 180 s for $0.197.

Findings worth noting across our runs (all with verbatim, verified locations in the dossiers; not every run finds each one):

* **Strittmatter 1993:** the reported Z = 2.44 (P = 0.014) for the APOE-ε4 frequency difference cannot be
  reproduced. The paper's own means and SEs give Z ≈ 5.1, and the Table 1 counts give Z ≈ 7.1, so the claim is
  stronger than reported: this is a reporting error, not a contradiction. (The ±0.06 SE is consistent with 60
  alleles from 30 patients.) Confirmed by the second referee.
* **Cohen 2018 (CancerSEEK):** the text says two mutations were found in 47 % of the 805 cancers. Counting the
  supplied Table S2 gives about 27 %.
* **Mathys 2019:** the supplied author correction (swapped `early/late.pathology.mean` columns) is flagged. The
  reviewer also re-counts DEGs from the spreadsheet and reports count mismatches.
* **Meigs 2008:** Figure 1B counts and Table 3 C statistics were reproduced from the CSV files. The published
  correction is flagged.
* **Collection:** no data file, cohort name or accession ID is shared between papers, so no shared data is
  reported. The two Alzheimer papers address different questions and are not reported as conflicting.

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

*Second failure: a cheap model silently dropped its own evidence.* In one Haiku run on benchmark v3, Parsons
came back with all 8 claims *Cannot be assessed*. The citation checker had rejected nothing; the model had written
its evidence items with **no citations at all** (in the prompt-specified-JSON mode, where the schema is not
enforced by decoding). Our post-processing did the safe thing — evidence without a verifiable location cannot
support a verdict, so every verdict was downgraded — but the dossier lost its whole evidence check. *Fix:* the
citation-repair round now also lists every finding that has no citation and asks the model to add verbatim
ones (`pipeline._uncited`); in the following runs no paper lost its evidence check.

*Third failure: speed work exposed fragile JSON handling, and one paper lost its dossier.* After we ran more
calls in parallel to cut wall-clock time, a run of the starter collection produced **4 dossiers for 5 papers**.
Three things had gone wrong, all in the prompt-specified-JSON mode that the large review schema forces on Haiku:
(a) the model left out a required key (`finding`) in one evidence item, and rendering the dossier crashed after
the review itself had succeeded; (b) in another paper the model **echoed the JSON schema** (`type`,
`properties`, `required`…) around a nearly empty answer; (c) when two calls hit the "grammar too large" error at
the same moment, the second one failed instead of falling back. Since a missing dossier zeroes the whole
collection, this was the most dangerous failure we saw. *Fixes:* every answer is now validated against its
schema (`reviewer/jsoncheck.py`). Structural damage near the top (a missing section, an echoed schema) gets one
corrected copy from the model; small damage deep in a list is conformed deterministically (enum values matched
across case and spacing, unknown keys
dropped, missing ones filled with cautious values such as *Cannot be assessed*). Unescaped quotes inside verbatim
quotations are repaired before parsing. The schema fallback is decided per request, not by shared state. And as a
last resort the runner always writes a fallback dossier (`pipeline.write_fallback_dossier`). Finally the
reproduction agent was split in two phases: a free tool loop that ends with DONE, then one request for the review
with the schema enforced by the API, which compiles once the tool choice is off. In the four runs since (13 paper
reviews on Haiku, Sonnet and Opus) none needed the
prompt-specified mode for the review. Each fix has an offline test.

*Fourth, operational failure:* the first full run stalled because the free Gemini tier allows ~20 requests per
model per day and one paper needs 12–18. The run was rescued by adding a model fallback chain
(`reviewer/gemini_llm.py`) that switches to the next model when a quota is exhausted, and strips
model-specific thought signatures from the conversation so the switch can happen mid-review.

## 6. Run details

| | |
|---|---|
| Provider | Anthropic API (`api.anthropic.com`) via the `anthropic` Python SDK 2.17.0 |
| Model | `claude-haiku-5-5` for every stage: extraction, reproduction agent, error hunt, verifier, collection summary |
| Settings | effort `medium` for extraction and the final review, `low` for intermediate tool steps and citation repair; at most 8 Python executions per paper; all papers in parallel (up to 8); prompt caching of the paper bundle |
| Calls | 40 for the starter collection (7–9 per paper + 1 for the collection) |
| Tokens, starter collection | 1.00 M cache-write input, 0.45 M cache-read input, 0.19 M output (including thinking) |
| **Time, starter collection** | **120 s wall-clock** for 5 papers and the collection summary. Per paper 82–111 s (sum 496 s) |
| **Cost, starter collection** | **$0.225 in total, $0.045 per paper** (range $0.027–0.073) at list prices ($0.10 / $0.50 per M input / output tokens, $0.01 cache read, $0.125 cache write). Every call is priced by the model that served it, in `run_report.json` and in each dossier footer |
| Other dependencies | Python 3.11, PyMuPDF, pandas, NumPy, SciPy, statsmodels, scikit-learn, lifelines, openpyxl, xlrd, pyreadr, pyreadstat, pyarrow (exact versions in `requirements.txt`) |
| Alternative providers | OpenAI Chat Completions API over the standard library (`--provider openai`, model `gpt-6-luna`, key `OPENAI_API_KEY`). Google Gemini API via `google-genai` 3.7.0 (`--provider gemini`, model `gemini-3.5-flash`, with a fallback chain across Gemini models when a daily quota runs out). An earlier full run on the free tier took 24.6 min (rate limits) and would cost about $3.02 per collection at hydrogen's list price. |

Robustness measures that the benchmarks showed were needed for a small model:

* When a JSON schema is too large for constrained decoding on a model, that stage falls back to JSON specified in
  the prompt (decided per request, so concurrent calls are safe).
* Every answer is validated against its schema; structural damage gets one corrected copy, small damage is
  conformed deterministically (`reviewer/jsoncheck.py`). Unescaped quotes and bad escapes are repaired.
* Findings returned without any citation, or with citations that do not verify, get one **patch** repair: the
  model returns only replacement citations per location (about 1 k output tokens instead of re-writing an 8–10 k
  token answer). Otherwise they are dropped or downgraded, never kept uncited.
* A paper always gets a dossier: rendering errors and unexpected exceptions produce a fallback dossier.

Speed work, in order of effect (none of it changes what the model is asked to do):

* **Everything that can start at t = 0 does**: claim extraction, the reproduction agent and both error-hunt calls
  start together right after ingest; the agent receives the claims in its first tool result.
* **The error hunt is two short calls** (numbers, wording) instead of one long one: output length, not input,
  sets the latency of a call.
* **Low thinking effort where it does not change results**: extraction, intermediate tool steps, citation
  repair and the collection summary.
* **Patch-style citation repair** (above).
* **Large workbooks are parsed sheet by sheet in parallel processes** (openpyxl is CPU-bound): Mathys
  ingest 22–34 s → about 10 s, identical DataFrames.
* **Each Excel sheet is parsed once per run** (`reviewer/xlsx_cache.py`): ingest stores every sheet's cell values
  as pandas converts them, and the reproduction scripts read them back instead of re-parsing the workbook.
  Mathys's scripts each re-read six sheets of a 24 MB workbook, about 15 s per step; read from the cache, a sheet
  loads in milliseconds. Results are identical: the rest of pandas' reader (rows needed, trimming, header,
  skiprows, dtypes…) still runs, and the offline test plus a check over 17 workbooks × 8 read options show the
  same DataFrames. Untested pandas versions, in-memory files and non-default reader settings skip the cache.
* Parsed tables and paper bundles are cached per process, and the viewer re-uses page text layers (collection
  summary + viewer phase 105 s → about 15 s).

No web search, retrieval or other external tool was available to the model in any run.

## 7. Competition rules compliance

| Requirement | Where it is met |
|---|---|
| One dossier per paper with the seven sections | `render.render_dossier`; every paper gets one, even when a stage fails (a fallback dossier) |
| Each main claim labelled Verified / Contradicted / Cannot be assessed | `pipeline.assign_rubric_labels`; section 3 of each dossier |
| Citations: paper ID + file + page + section / table / figure | `locate.py` finds every quote and rewrites its location; unverifiable ones are removed |
| Documented problems kept apart from missing information | dossier section 5a and 5b |
| Collection summary | `collection_summary.md` (overlaps, conflicts, shared data, common weaknesses) |
| Evidence only from the supplied collection, plus what a paper cites | below; the model has no web search, retrieval or network |
| Models, versions, providers and dependencies disclosed | section 6 and section 8 |
| Time and cost reported | `run_report.json`, each dossier footer, section 6 |
| A documented failure | section 5 |
| No credentials in files | keys from the environment only; never written to outputs |
| No hand-editing of judged output | dossiers are written only by `run_review.py` |
| OSI-approved licence allowing commercial use | MIT (`LICENSE`) |

* **Evidence = the paper folder, plus what the paper itself cites (rules 5(a) and 5(a)(ii)).** No web search or
  retrieval tool is given to the model; the sandbox refuses network libraries and runs with a dead proxy; the prompt
  forbids outside knowledge as evidence. Everything inside the folder is used, corrections and errata included (the
  organisers confirmed this is allowed).
* **Resources the paper cites (rule 5(a)(ii)).** Code, not the model, reads the paper's text for the data, code and
  materials it names: accession numbers (GEO, SRA/ENA, ArrayExpress, PRIDE, dbGaP, EGA, Synapse), repositories
  (GitHub, GitLab, Bitbucket), archives (Zenodo, Figshare, Dryad, OSF), supplementary materials and "available on
  request" statements. Each dossier lists them with the verified page where the paper names them and whether the
  folder holds them, and the reviewer is told the same. With `--fetch-cited auto` (the default) a paper whose folder
  holds nothing but its PDF gets the public ones downloaded first, from the archive the paper names and nowhere else
  (GitHub, GitLab, Bitbucket, Zenodo, Figshare, OSF, GEO; 80 MB a file, 300 MB and 4 minutes a paper), into a mirror
  of its folder under `<out>/_with_cited/<paper>/cited/`; the collection itself is never modified. Controlled or
  account-only data (dbGaP, EGA, Synapse) is listed, not fetched. `--fetch-cited all` does it for every paper,
  `--fetch-cited off` never. Nothing searches for other people's assessments of a paper (rule 5(b)).
* **Disclosed endpoints only:** Anthropic API (default) or Google Gemini API (alternative).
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
