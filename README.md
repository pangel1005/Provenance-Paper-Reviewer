# Provenance — revisor de artículos científicos con trazabilidad

**Español** · [English](README.en.md) · [▶ Ver el video (2:41)](https://www.youtube.com/watch?v=cvZVM7-bQZk)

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

## Qué hay en este repositorio

**Para usarlo solo hacen falta dos archivos:**

| Archivo | Qué hace | Cómo se usa |
|---|---|---|
| `revisar.py` | **Revisa los artículos.** Es el programa principal: lee cada artículo con sus datos, rehace los análisis y escribe los dossiers y la página de resultados. | `python revisar.py --collection AI_Robotix_Hackathon_Papers --out outputs` |
| `demo.py` | **Abre la página de demo** en el navegador: subes los artículos, eliges el modelo, pulsas un botón y ves los resultados. Por dentro corre `revisar.py`. | `python demo.py` |
| `Iniciar_demo.bat` | Lo mismo que `demo.py`, con **doble clic en Windows**. La primera vez instala todo solo, incluido Python si falta. | doble clic |

**El resto:**

| Archivo o carpeta | Qué es |
|---|---|
| `reviewer/` | el código del revisor, un archivo por tarea (detalle más abajo) |
| `resultados/` | las cifras medidas de cada prueba: tiempo, costo, etiquetas y errores encontrados por cada modelo |
| `evaluation/` | la prueba de errores sembrados: los errores que metimos en copias de los artículos y el script que los puntúa |
| `tests/` | 40 pruebas automáticas que no necesitan clave, datos ni internet: `python tests/test_offline.py` |
| `notebooks/` | la misma revisión desde un notebook de Kaggle o Colab |
| `docs/` | el writeup (español e inglés) y la documentación técnica |
| `requirements.txt` | la lista de librerías que instala `pip install -r requirements.txt` |
| `Dockerfile`, `.dockerignore` | opcional: para correrlo dentro de un contenedor Docker |
| `LICENSE` | licencia MIT: se puede usar y modificar libremente |
| `.gitignore`, `.gitattributes` | configuración de Git (qué no se sube, finales de línea); no hay que tocarlos |

## Cómo probarlo

Antes de empezar, descarga los artículos del concurso. No están en este repositorio, porque las reglas no permiten
redistribuirlos: entra en la [página de datos del concurso](https://www.kaggle.com/competitions/ai-robotix-hackathon/data), acepta las reglas y descarga el archivo.

### Opción A: Windows, con doble clic (la más fácil)

1. Descarga este proyecto con el botón verde **Code → Download ZIP** y descomprímelo.
2. Descomprime los artículos del concurso **dentro de la carpeta del proyecto**. Debe quedar una carpeta
   `AI_Robotix_Hackathon_Papers` junto a `Iniciar_demo.bat`.
3. Haz doble clic en **`Iniciar_demo.bat`**. La primera vez instala todo solo, **también Python si no lo tienes**
   (unos 5 a 10 minutos, con internet). Después se abre la página de Provenance en el navegador. Las siguientes
   veces abre directo.
4. Pulsa **Subir artículos** y elige el motor con la clave que tengas. Al elegirlo, pega tu clave en el cuadro que
   aparece:
   * **Claude Haiku 5.5** (clave de Anthropic, recomendado): los 5 artículos en unos 2 minutos por unos $0.22.
   * **GPT-6 Luna** (clave de OpenAI): unos $0.16.
   * **Gemini 3.5 Flash** (clave de Google): unos $1.50.
   * **Solo comprobación**: gratis y sin clave. Lee todos los archivos y hace los chequeos numéricos.

   Pulsa **Ejecutar revisión**. Cada artículo aparece en la página en cuanto termina.

Para volver a abrir la página otro día, haz doble clic otra vez en `Iniciar_demo.bat`.

### Opción B: desde la terminal (Windows, Mac o Linux)

Necesitas Python 3.11, 3.12, 3.13 o 3.14 (recomendado 3.12).

**1. Descarga e instala**

```bash
git clone https://github.com/pangel1005/Provenance-Paper-Reviewer.git
cd Provenance-Paper-Reviewer
python -m venv .venv
```

Activa el entorno. En Windows: `.venv\Scripts\activate`. En Mac o Linux: `source .venv/bin/activate`. Luego:

```bash
pip install -r requirements.txt
```

**2. Pon los artículos** del concurso dentro de la carpeta del proyecto, en `AI_Robotix_Hackathon_Papers`.

**3. Prueba gratis, sin clave** (20 segundos):

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --check
```

**4. Pon una clave** de cualquiera de estos tres proveedores:

| Proveedor | Mac / Linux | Windows (PowerShell) |
|---|---|---|
| Claude (recomendado) | `export ANTHROPIC_API_KEY=tu_clave` | `$env:ANTHROPIC_API_KEY="tu_clave"` |
| GPT | `export OPENAI_API_KEY=tu_clave` | `$env:OPENAI_API_KEY="tu_clave"` |
| Gemini | `export GEMINI_API_KEY=tu_clave` | `$env:GEMINI_API_KEY="tu_clave"` |

**5. Corre la revisión** (2 minutos y unos $0.22 para 5 artículos con Claude):

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers
```

Para tener los dossiers en español, añade `--lang es`.

**6. Mira los resultados:** abre `outputs/index.html` en el navegador, o corre `python demo.py` para la página de
Provenance. Haz clic en cualquier cita y verás la frase resaltada en el PDF, la celda en la tabla o la línea del
script. En `outputs/` están también el dossier de cada artículo (`<artículo>/dossier.md`), el resumen de la colección
(`collection_summary.md`) y el tiempo y costo (`run_report.json`).

### Ver los resultados sin clave y sin gastar

La entrega en Kaggle trae adjunta nuestra ejecución grabada (`Provenance_recorded_run.zip`). Descomprímela dentro de
la carpeta del proyecto y corre:

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --replay recorded_run
```

En 40 segundos, sin clave, repite la revisión completa con las respuestas grabadas del modelo y deja la página de
resultados en `outputs/`. Para revisar cada cita de nuevo, sin ningún modelo:

```bash
python revisar.py --collection AI_Robotix_Hackathon_Papers --audit
```

Si instalaste con la opción A, abre una terminal en la carpeta del proyecto y escribe `.venv\Scripts\python` en lugar
de `python`.

### Opción C: en Kaggle, sin instalar nada

Abre [`notebooks/provenance_review.ipynb`](notebooks/provenance_review.ipynb) en un notebook del concurso, que ya
trae los artículos. Guarda tu clave en *Add-ons → Secrets* y ejecuta todas las celdas. También funciona en Colab.

## Por qué Claude Haiku y no un modelo más grande

Medido con los 8 errores sembrados (4 artículos), todos los modelos que probamos los encuentran: Haiku 5.5 8/8 por
**$0.18–0.21** (7/8 en una de cuatro ejecuciones), Sonnet 5.5 8/8 por $2.88, Opus 5.5 8/8 por $6.51, GPT-6 Luna
8/8 por $0.15 y Gemini 3.5 Flash 8/8 por $1.20. Un modelo más grande cuesta de 14 a 33 veces más sin ninguna mejora
medida, y como segundo revisor lo hizo peor (Sonnet y Opus descartaron cada uno un error real: 7/8). La
recomendación final la fijan reglas deterministas, no el modelo. Quien quiera otro modelo tiene `--preset max` y
`--provider openai|gemini`.

**Todas las cifras de cada prueba** (cada modelo, cada ejecución, cada error sembrado) están en
[`resultados/`](resultados/README.md).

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

## El código por dentro

| Carpeta o archivo | Qué es |
|---|---|
| `revisar.py` | el comando principal (el que corren los jueces) |
| `demo.py`, `Iniciar_demo.bat` | la página de demo, opcional: el mismo proceso, lanzado desde el navegador |
| `reviewer/` | el revisor, un archivo por tarea: lectura (`ingest.py`), chequeos numéricos (`checks.py`), recursos citados (`resources.py`), el flujo de cada artículo (`pipeline.py`), clientes de modelos (`llm.py` Claude, `openai_llm.py` GPT, `gemini_llm.py` Gemini), entorno aislado (`sandbox.py`), verificación de citas (`locate.py`), auditoría sin modelo (`audit.py`), grabar y repetir (`recording.py`), dossiers (`render.py`), resumen de colección (`collection.py`) y la página de resultados (`viewer.py`) |
| `tests/` | 40 tests sin clave, sin datos y sin red: `python tests/test_offline.py` |
| `notebooks/` | la misma ejecución desde un notebook (Kaggle, Colab, Jupyter) |
| `resultados/` | las cifras medidas de cada prueba: tiempo, costo, etiquetas, citas y errores sembrados encontrados por cada modelo |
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
* **Sin edición a mano** de los resultados: los dossiers los escribe solo `revisar.py`.
* **Licencia MIT**, aprobada por la OSI y compatible con uso comercial.

La tabla completa de requisitos está en la [sección 7](docs/TECHNICAL.md#7-competition-rules-compliance).

## Si algo falla

* **El doble clic no abre nada o se cierra enseguida:** abre una terminal en la carpeta y escribe
  `Iniciar_demo.bat`; verás el mensaje de error. Lo más común es no tener internet la primera vez.
* **No encuentra los artículos:** la carpeta debe llamarse `AI_Robotix_Hackathon_Papers` y estar junto a
  `Iniciar_demo.bat`, con una subcarpeta por artículo. También puedes arrastrarla a la página.
* **El navegador no se abre solo:** entra en `http://127.0.0.1:8770`.
* **El proveedor rechaza la clave o no tiene saldo:** revisa la clave y el saldo en la página del proveedor, o
  elige otro motor. «Solo comprobación» funciona sin clave.
* **Quieres ver los resultados sin gastar:** usa la ejecución grabada (sección «Ver los resultados sin clave y sin gastar»).

## Seguridad

* El código Python que escribe el modelo corre en un **proceso aparte**, con la carpeta del artículo como única
  entrada, un límite de 180 s por cálculo, y se rechaza si intenta usar la red, lanzar otros programas o borrar
  archivos.
* No es un aislamiento del sistema operativo: para artículos de origen desconocido, conviene correrlo en una
  máquina virtual o con Docker (`Dockerfile`).
* Las claves se leen del entorno o de la página y **nunca se escriben** en disco ni en los resultados.

## Límites conocidos

* **Detección frente a etiquetas:** detecta los 8 errores sembrados, pero solo 5 de 8 cambian la etiqueta de su
  afirmación, porque la búsqueda de errores corre antes de que existan las afirmaciones.
* **Variación entre ejecuciones:** una de cuatro ejecuciones encontró 7 de 8, y el número de afirmaciones cambia en
  uno o dos. Por eso existe `--replay`: repite una revisión concreta exactamente.
* **Errores de diseño propio:** los errores sembrados los diseñamos nosotros; otros tipos de error pueden
  detectarse menos.

El detalle, con el fallo documentado, está en el [writeup](docs/WRITEUP_es.md).

## Créditos

Provenance usa estas bibliotecas de código abierto: PyMuPDF (PDF), pandas, NumPy, SciPy, statsmodels,
scikit-learn y lifelines (cálculos), openpyxl y xlrd (Excel), pyreadr y pyreadstat (R, SPSS y Stata), pyarrow
(Parquet) y los SDK oficiales de Anthropic, OpenAI y Google. Los artículos del concurso no están en este
repositorio. Licencia MIT.

## Documentación

* [`README.en.md`](README.en.md): este README en inglés.
* [`docs/WRITEUP_es.md`](docs/WRITEUP_es.md): el writeup y la documentación técnica completa en español.
* [`docs/TECHNICAL.md`](docs/TECHNICAL.md): la documentación técnica en inglés (diseño, flujo, opciones, todos los
  resultados, el fallo documentado, detalles de ejecución, reglas y dependencias).
