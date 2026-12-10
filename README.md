# Provenance — revisor de artículos científicos con trazabilidad

**Español** · [English](README.en.md)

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

## Cómo probarlo (6 pasos)

Solo necesitas Python 3.10 o más reciente.

**Paso 1. Descarga e instala**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
pip install -r requirements.txt
```

**Paso 2. Descarga los artículos del concurso.** No están en este repositorio, porque las reglas no permiten
redistribuirlos. Entra en la [página de datos del concurso](https://www.kaggle.com/competitions/ai-robotix-hackathon/data),
acepta las reglas y descarga los datos (o usa `kaggle competitions download -c ai-robotix-hackathon`). Descomprímelos
dentro de la carpeta del proyecto. En los pasos siguientes, `AI_Robotix_Hackathon_Papers` es esa carpeta; si la tuya
se llama distinto, usa su nombre.

También sirve cualquier otra carpeta de artículos, con un PDF o una subcarpeta por artículo.

**Paso 3. Prueba gratis, sin clave** (20 segundos). Comprueba que lee todos los archivos de los artículos.

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers --check
```

**Paso 4. Pon una clave** de cualquiera de estos tres proveedores:

| Proveedor | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recomendado) | `export ANTHROPIC_API_KEY=tu_clave` | `$env:ANTHROPIC_API_KEY="tu_clave"` |
| GPT | `export OPENAI_API_KEY=tu_clave` | `$env:OPENAI_API_KEY="tu_clave"` |
| Gemini | `export GEMINI_API_KEY=tu_clave` | `$env:GEMINI_API_KEY="tu_clave"` |

**Paso 5. Corre la revisión** (2 minutos y unos $0.22 para 5 artículos con Claude).

```bash
python run_review.py --collection AI_Robotix_Hackathon_Papers
```

Para tener los dossiers en español, añade `--lang es`.

**Paso 6. Mira los resultados.** Abre `outputs/index.html` en el navegador. Haz clic en cualquier cita y verás la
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

* **Kaggle (lo más fácil, sin descargar nada):** abre [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb)
  en un notebook del concurso, que ya trae los artículos. Guarda tu clave en *Secrets* y ejecuta todas las celdas.
  También funciona en Colab.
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
| `docs/` | el writeup (`WRITEUP_es.md` en español, `WRITEUP.md` en inglés) y la documentación técnica en inglés (`TECHNICAL.md`) |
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

* [`README.en.md`](README.en.md): este README en inglés.
* [`docs/WRITEUP_es.md`](docs/WRITEUP_es.md): el writeup y la documentación técnica completa en español.
* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): la documentación técnica en inglés (diseño, flujo, opciones, todos los
  resultados, el fallo documentado, detalles de ejecución, reglas y dependencias).
