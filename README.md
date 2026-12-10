# Provenance — revisor de artículos científicos con trazabilidad

**Español** · [**English**](#english)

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
| Prueba de errores sembrados (8 errores difíciles) | **8/8** con el código final; 7/8 en la validación anterior ([sección 4](docs/TECHNICAL.md#4-results)) |
| Tiempo y costo | **2 minutos y $0.22 por los 5 artículos** (≈ $0.045 por artículo), Claude Haiku 5.5; con el código final **86 s por artículo** de media, ≈ $0.055 |

**¿Por qué 7 de 28 y no 28 de 28?** «Contradicha» significa que los propios materiales del artículo tienen pruebas en
contra de esa afirmación. En artículos publicados y revisados, la mayoría de las afirmaciones se sostienen. Un
revisor que contradice todo no es estricto: se equivoca. La medida de acierto es la prueba de errores sembrados.

## Cómo probarlo (5 pasos)

Solo necesitas Python 3.10 o más reciente.

**Paso 1. Descarga e instala**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**Paso 2. Prueba gratis, sin clave** (20 segundos). Comprueba que lee todos los archivos de los artículos.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --check
```

Cambia `AI_Robotix_Hackathon_Papers` por la ruta de tu carpeta de artículos.

**Paso 3. Pon una clave** de cualquiera de estos tres proveedores:

| Proveedor | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recomendado) | `export ANTHROPIC_API_KEY=tu_clave` | `$env:ANTHROPIC_API_KEY="tu_clave"` |
| GPT | `export OPENAI_API_KEY=tu_clave` | `$env:OPENAI_API_KEY="tu_clave"` |
| Gemini | `export GEMINI_API_KEY=tu_clave` | `$env:GEMINI_API_KEY="tu_clave"` |

**Paso 4. Corre la revisión** (2 minutos y unos $0.22 para 5 artículos con Claude).

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers
```

Para tener los dossiers en español, añade `--lang es`.

**Paso 5. Mira los resultados.** Abre `outputs/index.html` en el navegador. Haz clic en cualquier cita y verás la
frase resaltada en el PDF, la celda en la tabla o la línea del script.

Los archivos están en la carpeta `outputs/`:

* `index.html`: la página de resultados (funciona sin internet).
* `<artículo>/dossier.md`: la revisión de cada artículo.
* `collection_summary.md`: el resumen de la colección.
* `run_report.json`: tiempo y costo.

### Comprobarlo sin clave y sin gastar

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --audit
```

Vuelve a buscar cada cita en su archivo, sin usar ningún modelo. En nuestra ejecución encontró las 366 de 366.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --replay carpeta_grabada --out outputs_repeticion
```

Repite una revisión completa con las respuestas grabadas del modelo, sin clave. Con la ejecución grabada que va
adjunta a la entrega, da los mismos 5 dossiers en 40 segundos.

### Otras formas de probarlo

* **Kaggle o Colab:** abre [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb), guarda tu clave en
  *Secrets* y ejecuta todas las celdas.
* **Página de demo:** corre `python launcher.py` (en Windows, doble clic en `Iniciar_demo.bat`). Se abre
  `http://127.0.0.1:8770`. Pulsa **Subir artículos**, arrastra los PDF o carpetas, pega tu clave y pulsa
  **Ejecutar revisión**. La opción **Solo comprobación** es gratis.

## Por qué Claude Haiku y no un modelo más grande

Medido con los 8 errores sembrados (4 artículos), todos los modelos que probamos los encuentran: Haiku 5.5 8/8 por
**$0.18–0.21** (7/8 en una de cuatro ejecuciones), Sonnet 5.5 8/8 por $2.88, Opus 5.5 8/8 por $6.51, GPT-6 Luna
8/8 por $0.15 y Gemini 3.5 Flash 8/8 por $1.20. Un modelo más grande cuesta de 14 a 33 veces más sin ninguna mejora
medida, y como segundo revisor lo hizo peor (Sonnet y Opus descartaron cada uno un error real: 7/8). La
recomendación final la fijan reglas deterministas, no el modelo. Quien quiera otro modelo tiene `--preset max` y
`--provider openai|gemini`.

## Qué contiene un dossier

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

## Estructura del repositorio

| Carpeta o archivo | Qué es |
|---|---|
| `run_review.py` | el comando principal (el que corren los jueces) |
| `launcher.py`, `Iniciar_demo.bat` | la página de demo, opcional: el mismo proceso, lanzado desde el navegador |
| `reviewer/` | el revisor, un archivo por tarea: lectura (`ingest.py`), chequeos numéricos (`checks.py`), recursos citados (`resources.py`), el flujo de cada artículo (`pipeline.py`), clientes de modelos (`llm.py` Claude, `openai_llm.py` GPT, `gemini_llm.py` Gemini), entorno aislado (`sandbox.py`), verificación de citas (`locate.py`), auditoría sin modelo (`audit.py`), grabar y repetir (`recording.py`), dossiers (`render.py`), resumen de colección (`collection.py`) y la página de resultados (`viewer.py`) |
| `tests/` | 40 tests sin clave, sin datos y sin red: `python tests/test_offline.py` |
| `notebooks/` | la misma ejecución desde un notebook (Kaggle, Colab, Jupyter) |
| `evaluation/` | la prueba de errores sembrados: los conjuntos v1–v3, `plant_errors.py` (crea las copias) y `score_planted.py` (puntúa una ejecución) |
| `tools/` | resumir una ejecución, la validación completa con la API y `video/` (cómo se hizo el video de la demo) |
| `docs/` | el writeup en español (`WRITEUP_es.md`, la documentación técnica completa en español) y en inglés (`WRITEUP.md`), `TECHNICAL.md` (documentación técnica en inglés) y `PROJECT_CONTEXT.md` (estado del proyecto) |
| `Dockerfile`, `requirements.txt`, `LICENSE` | contenedor opcional, dependencias con versión fija, licencia MIT |

## Reglas de la competición

* **Las pruebas salen solo de la carpeta de cada artículo, más lo que el propio artículo cita** (reglas 5(a) y
  5(a)(ii)). El modelo no tiene búsqueda web, ni recuperación externa, ni red. El código encuentra los datos, el
  código y los materiales que nombra cada artículo, los lista en su dossier con la página verificada donde aparecen
  y, si la carpeta solo trae el PDF, descarga los públicos del archivo que cita el artículo (`--fetch-cited`;
  `off` lo desactiva). Nada busca evaluaciones de otras personas (regla 5(b)).
* **Modelos y proveedores declarados:** Anthropic `claude-haiku-5-5` (por defecto); OpenAI `gpt-6-luna` y Google
  `gemini-3.5-flash` como alternativas.
* **Sin claves en archivos:** se leen del entorno y nunca se escriben en los resultados.
* **Los datos de la competición no están en este repositorio** (`.gitignore` los excluye).
* **Sin edición a mano** de los resultados: los dossiers los escribe solo `run_review.py`.
* **Licencia MIT**, aprobada por la OSI y compatible con uso comercial.

La tabla completa de requisitos está en la [sección 7](docs/TECHNICAL.md#7-competition-rules-compliance).

## Documentación

* [`docs/WRITEUP_es.md`](docs/WRITEUP_es.md): el writeup y la documentación técnica completa en español.
* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): la documentación técnica en inglés (diseño, flujo, opciones, todos los
  resultados, el fallo documentado, detalles de ejecución, reglas y dependencias).

---

## English

**Provenance — a traceable paper reviewer.** *AI Robotix Hackathon entry.* Provenance reads each paper in a collection together with its supplements, data and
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

### How to try it (5 steps)

All you need is Python 3.10 or newer.

**Step 1. Download and install**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**Step 2. Free test, no key** (20 seconds). Checks that every file of the papers can be read.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --check
```

Replace `AI_Robotix_Hackathon_Papers` with the path to your papers folder.

**Step 3. Set one key**, from any of these three providers:

| Provider | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recommended) | `export ANTHROPIC_API_KEY=your_key` | `$env:ANTHROPIC_API_KEY="your_key"` |
| GPT | `export OPENAI_API_KEY=your_key` | `$env:OPENAI_API_KEY="your_key"` |
| Gemini | `export GEMINI_API_KEY=your_key` | `$env:GEMINI_API_KEY="your_key"` |

**Step 4. Run the review** (2 minutes and about $0.22 for 5 papers with Claude).

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers
```

**Step 5. See the results.** Open `outputs/index.html` in a browser. Click any citation to see the quote highlighted
in the PDF, the cell in the table, or the line of the script.

The files are in the `outputs/` folder:

* `index.html`: the results page (works offline).
* `<paper>/dossier.md`: the review of each paper.
* `collection_summary.md`: the collection summary.
* `run_report.json`: time and cost.

#### Check it without a key, at no cost

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --audit
```

Looks up every citation again in its file, with no model. On our run it found all 366 of 366.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --replay recorded_folder --out outputs_replay
```

Repeats a whole review from the recorded model replies, with no key. With the recorded run attached to the
submission, it gives the same 5 dossiers in 40 seconds.

#### Other ways to try it

* **Kaggle or Colab:** open [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb), save your key in
  *Secrets* and run all cells.
* **Demo page:** run `python launcher.py` (on Windows, double-click `Iniciar_demo.bat`). It opens
  `http://127.0.0.1:8770`. Click **Upload papers**, drop the PDFs or folders, paste your key and click **Run the review**.
  The **Check only** option is free.

### Why Claude Haiku and not a bigger model

Measured on the 8 planted errors (4 papers), every model we tried finds them all: Haiku 5.5 8/8 for **$0.18–0.21**
(7/8 in one of four runs), Sonnet 5.5 8/8 for $2.88, Opus 5.5 8/8 for $6.51, GPT-6 Luna 8/8 for $0.15, Gemini 3.5
Flash 8/8 for $1.20. A bigger model costs 14–33× more for no measured gain, and as a second referee it did worse
(Sonnet and Opus each dropped one real error, 7/8). The recommendation itself follows deterministic rules, not the
model. `--preset max` and `--provider openai|gemini` are there for anyone who wants another model.

### What a dossier contains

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

### Repository layout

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
tools/                 summarise a run, full API validation, video/ (how the demo video was made)
docs/                  write-ups (English, Spanish), TECHNICAL.md (full technical documentation), PROJECT_CONTEXT.md
```

The system accepts papers from any field in the starter folder layout. It reads PDF, CSV/TSV, Excel, ODS, Stata,
SPSS, Parquet/Feather, R data, Word, JSON/text and code files, and ZIP archives. Papers are reviewed in parallel
(up to 8; `--workers` changes this). The model has no web search or retrieval tool.

### Documentation

* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): design, pipeline, setup options, all results, the documented failure, run
  details, rules compliance, dependencies.
* [`docs/WRITEUP.md`](docs/WRITEUP.md): the competition write-up.

