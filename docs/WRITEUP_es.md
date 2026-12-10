# Provenance — revisor trazable de artículos (informe)

> Código: https://github.com/pangel1005/Provenance-Paper-Reviewer (MIT). Se corre con un comando o desde un notebook (Kaggle, Colab); ver el README.

## El problema que atacamos

Los revisores no tienen tiempo de re-ejecutar el código ni verificar cada número, y sus reseñas rara vez dicen
*dónde* está la evidencia. Nuestro sistema hace las dos cosas: **rehace los análisis** con los datos
suministrados y **demuestra cada afirmación con una cita verificada por código**.

## De un vistazo: cada criterio de evaluación

| Criterio | Qué hace Provenance | Pruebas |
|---|---|---|
| **Trazabilidad** (25) | El modelo tiene que citar; el código encuentra cada cita en el archivo citado y reescribe su ubicación (ID del artículo, archivo, página, sección, celda de tabla o línea de script). Una cita que no encuentra se elimina, nunca se muestra, y un veredicto que se queda sin pruebas pasa a *No evaluable*. | 358 citas verificadas en la colección inicial, 4 eliminadas solas; cada una abre su página del PDF resaltada en el visor |
| **Calidad de la revisión** (30) | Vuelve a correr los análisis en un entorno de Python aislado, con dos búsquedas de errores independientes y un segundo revisor. Las siete secciones del dossier, con los problemas documentados separados de la información que falta. | 8 de 8 errores sembrados difíciles encontrados con el código final (7/8 en una ejecución anterior); 28 afirmaciones: 15 Verificadas, 7 Contradichas, 6 No evaluables |
| **Juicio ante la incertidumbre** (10) | *No evaluable* cuando falta material; confianza limitada cuando un tercio de las afirmaciones no se puede evaluar; la recomendación no puede contradecir los hallazgos de la propia revisión ni ir más allá de lo que permiten las pruebas fuertes; las dudas se convierten en preguntas para los autores. | Cada ajuste queda escrito en el dossier |
| **Reproducibilidad** (10) | Una instalación y un comando, o un notebook para Kaggle y Colab; funciona con una clave de Claude, GPT o Gemini; una comprobación gratis sin clave; `--audit` vuelve a comprobar cada cita y cada archivo sin modelo; `--replay` repite una revisión grabada entera sin clave y sin costo; cada reanálisis guardado como script con su salida; dependencias con versión fija; Docker. | 40 tests sin red; probado desde un clon limpio en Windows; GPT-6 Luna también detecta 8 / 8 errores sembrados |
| **Velocidad** (10) | Todo lo que puede empezar a la vez empieza a la vez: la extracción de afirmaciones, las búsquedas de errores y el reanálisis arrancan juntos, los artículos van en paralelo y la respuesta final, la más larga, se escribe en dos partes simultáneas. | **86 s por artículo** de media con el código final (62–110 s); los 5 artículos en unos 2 minutos |
| **Coste** (10) | El modelo de Claude más barato en todas las etapas. Las citas las garantiza el código, no un modelo más grande. | **$0,22–0,28 por los 5 artículos, unos $0,05 por artículo**; Sonnet y Opus encontraron los mismos errores sembrados a 13 y 30 veces el costo |
| **Writeup** (5) | Este documento, en inglés y en español, con un fallo documentado y todos los detalles de la ejecución. | `docs/WRITEUP.md`, `docs/WRITEUP_es.md` |

## Idea central: nunca confiar en el modelo sobre *dónde* está algo

1. El modelo debe citar con una **cita textual** (8–40 palabras de un PDF, el valor exacto de una celda, o una
   línea de un script).
2. Un verificador determinista busca esa cita en el archivo real (PDF, CSV/XLSX, código, salidas de
   reproducción) y **reescribe la ubicación** (página, sección, tabla/figura, hoja + fila/celda, líneas) desde
   donde realmente la encontró.
3. Las citas que no aparecen se eliminan y quedan registradas en `citation_audit.json`; el modelo tiene una
   ronda para corregirlas. Si un veredicto se queda sin evidencia verificable, baja automáticamente a
   **"Cannot be assessed"**.

Resultado: una cita fabricada no puede llegar al dossier (la regla del concurso le da cero puntos).

## Cómo funciona

1. **Ingesta.** Texto por página, con secciones y leyendas de tablas y figuras; tablas con coordenadas de hoja de
   cálculo; objetos R (`.rda`); código numerado; hash SHA-256 de cada archivo. Los fragmentos editados dentro del
   PDF, incluida la primera o la última línea de un párrafo, se reubican en su frase. Si no, la extracción los
   saca de contexto, que es justo lo que pasa con los errores plantados.
2. **Chequeos deterministas y pistas** (sin modelo):
   - porcentajes `a/b (p%)`, estimador dentro de su IC 95 %, simetría del IC, P recalculado desde el IC y
     χ²/t/F/z → P (estilo *statcheck*);
   - **números del abstract que no aparecen en ningún otro lugar** y valores de datos que no aparecen en el paper;
   - **cuantificadores contradichos por su propio conteo** ("nearly all" con 5 de 16).
   Las pistas llegan al modelo con su ubicación exacta.
3. **Extracción de afirmaciones** (LLM, JSON estructurado): resumen de 150 palabras como máximo y de 4 a 8
   afirmaciones principales con sus números y citas.
4. **Dos lecturas independientes, en paralelo:**
   - **Agente de reproducción** (LLM + Python). Usa la herramienta `run_python` en un proceso aislado y sin red:
     carga los datos, recalcula y compara (`REPORTADO x | REPRODUCIDO y | COINCIDE`). Cada paso queda guardado
     como `repro/step_NN.py` más su salida, y se vuelve evidencia citable. Al terminar responde DONE y la revisión
     se escribe en dos partes a la vez (el veredicto de cada afirmación; los hallazgos), cada una con un esquema
     JSON que impone la API, y se unen.
   - **Cazadores de errores.** Dos llamadas cortas, con otro prompt (números; redacción), que solo releen el paper
     contra una lista de tipos de error: el mismo dato con valores distintos, totales, estimador/IC/P, un número que contradice su propia
     frase o sus unidades, datos frente a texto, lenguaje causal o exagerado, y frases que se contradicen.
     Corren **al mismo tiempo** que el agente, así que no añaden tiempo de espera.
5. **Verificador de citas**, con una ronda de reparación que también pide citas para los hallazgos que llegaron
   sin ninguna.
6. **Segundo árbitro.** Revisa cada problema solo con sus citas verificadas: lo confirma, baja su severidad o lo
   descarta (no demostrado o duplicado). Es la principal defensa contra los falsos positivos. Después, el código
   une dos hallazgos que citan el mismo pasaje y nombran el mismo número, y califica como menor una diferencia que
   solo se explica por redondeo.
7. **Calibración determinista.**
   - Un veredicto sin evidencia baja a *Cannot be assessed*.
   - La recomendación no puede contradecir los hallazgos: un problema mayor obliga al menos a *Minor revision*,
     y uno crítico al menos a *Major revision*.
   - Una afirmación con un problema grave no puede quedar como *Supported*.
   - *Major revision* o *Reject* exige evidencia fuerte: un problema crítico, una afirmación principal contradicha
     o una reproducción fallida de una afirmación principal; si no, *Minor revision*. En 141 revisiones guardadas,
     el modelo recomendaba *Major revision* al 86 % de los papers originales y al 96 % de los plantados; con este
     techo queda 66 % frente a 93 %.
   - **Etiquetas del rubro.** Cada afirmación recibe una de las tres etiquetas que pide el jurado: **Verified**,
     **Contradicted** o **Cannot be assessed**. Se asignan de forma determinista a partir de nuestro veredicto de
     cuatro niveles. Un *Partially supported* pasa a **Contradicted** solo si algo contradice directamente la
     afirmación (evidencia marcada como contradictoria, una reproducción fallida o un problema crítico ligado a
     ella); si no, queda **Verified** con la salvedad escrita. El veredicto fino se conserva en el dossier.
8. **Dossier** con las 7 secciones exigidas, en Markdown y JSON, y **resumen de colección**: solapamientos
   deterministas (hash de archivos, cohortes, identificadores de repositorio) más una síntesis con citas
   verificadas.

## Visor de resultados

Cada corrida genera además `index.html`, un visor que funciona sin conexión. **Al hacer clic en cualquier cita se
abre la evidencia misma**: la página del PDF con el pasaje resaltado, las filas de la tabla con la celda citada o el
script de reproducción con la línea marcada, así que un juez comprueba cada hallazgo en segundos. La vista *PDF
anotado* pone las notas de la revisión en el margen, junto a los pasajes que citan. Un gráfico da un bloque por
afirmación (altura: citas verificadas que la respaldan; color: su etiqueta), y cada bloque abre su fuente. La página
está en inglés o en español. Para una demostración en vivo, `launcher.py` sirve la misma página con un botón *Subir
artículos*: se suelta un PDF o una carpeta y cada dossier aparece en cuanto se escribe.

## Decisiones de diseño

* **Python en lugar de "razonar" números**: los LLM se equivocan con la aritmética; el código no.
* **Un solo comando** (`python run_review.py --collection ... --out ...`), sin pasos manuales. Con `--check` los
  jueces pueden verificar en 20 s, sin clave, que el sistema lee todos los archivos de su colección.
* **Costo y tiempo mínimos.** Un solo modelo barato (Claude Haiku 5.5) en todas las etapas, con razonamiento
  medio para la revisión final y bajo para los pasos intermedios. Todos los papers van en paralelo, y la
  colección y el paper se guardan en caché.
* **Proveedor intercambiable.** Claude por defecto; GPT o Gemini como alternativas (8/8 errores sembrados con
  cada uno). Cada etapa puede usar otro modelo (`--hunt-model`, `--verify-model`).
* **Cualquier área científica**: PDF, CSV/Excel, Stata, SPSS, Parquet, datos de R, Word, código y ZIP; el
  sandbox trae SciPy, statsmodels, scikit-learn y lifelines para rehacer regresiones, curvas ROC y supervivencia.
* **Siempre hay dossier**: si algo falla, se escribe uno de respaldo (un dossier faltante anula la colección).

## Resultados

**Errores plantados.** Construimos tres conjuntos editando copias de los papers. El sistema final detecta:

| Conjunto | Tipos de error | Detectados |
|---|---|---|
| v1 (5 errores) | números en el abstract, CSV frente a leyenda, IC frente a P, "nearly all" con 5 de 16 | **5 / 5** |
| v2 (8 errores, 4 papers) | lo anterior más P 0,11 → 0,011 y un denominador 812 → 182 | **8 / 8**, todos calificados como mayores; 155 s; $0,12 |
| v3 (8 errores difíciles, sin pista automática) | lenguaje causal, categoría equivocada, edad que contradice "más jóvenes", unidades (meses por años), "significativo" con P = 0,37, una frase que contradice la siguiente | **8 / 8**, todos mayores; 233 s; $0,12 |

**Búsqueda de modelos.** Probamos estas opciones:
- Claude Haiku, Sonnet y Opus;
- Gemini flash-lite, flash y hydrogen;
- Gemma 4;
- un modelo local (qwen3:8b con Ollama).

La lección principal fue que **una segunda lectura independiente vale más que un modelo más grande**:
- Haiku solo detectaba 7/8 en v3.
- Haiku más un cazador Haiku en paralelo detecta 8/8 por $0,01 extra por paper.
- Usar Sonnet como cazador y verificador costó 6 veces más y detectó 7/8, porque su verificador, más estricto,
  descartó un error real.
- El modelo local tardaba unas 2 horas por paper en una GPU de 8 GB, y los jueces necesitarían el mismo hardware.
  Aun así quedó como proveedor de prueba (`--provider local`, vía Ollama), para correr el sistema sin clave.

**Cada modelo de Claude como modelo principal** (v3, todas las etapas con ese modelo, misma versión del código):

| Modelo | Detectados v3 | Tiempo total | Por paper | Costo total |
|---|---|---|---|---|
| Haiku 5.5 (por defecto) | **8 / 8** | 134 s | 102–126 s | **$0,22** |
| Sonnet 5.5 | 8 / 8 | **94 s** | 42–81 s | $2,88 |
| Opus 5.5 | 8 / 8 | 185 s | 73–166 s | $6,51 |

Los tres detectan todo, así que Haiku sigue por defecto: es 13 veces más barato que Sonnet y 30 veces más barato
que Opus. Sonnet es más rápido solo porque escribe unas 4 veces menos tokens de salida.

**Otros proveedores** (9 de diciembre; mismo código, todas las etapas con ese modelo). Los jueces pueden ejecutar la
revisión con la clave que tengan: `--provider openai` lee `OPENAI_API_KEY` y `--provider gemini` lee
`GEMINI_API_KEY`; con una sola clave definida, se elige ese proveedor sin la opción.

| Modelo principal | Detectados v3 | v3, tiempo / costo (4 papers) | Colección inicial, tiempo / costo (5 papers) |
|---|---|---|---|
| Claude Haiku 5.5 (por defecto) | 8 / 8 | 134 s / $0,22 | 120 s / $0,225 |
| GPT-6 Luna (`--provider openai`) | **8 / 8** | 134 s / **$0,15** | 132 s / **$0,16** |
| Gemini 3.5 Flash (`--provider gemini`) | **8 / 8** | 145 s / $1,20 | – |

GPT-6 Luna iguala a Haiku en los errores sembrados y cuesta un 30 % menos. En la colección inicial señaló menos
problemas (2 de 27 afirmaciones contradichas, frente a 7 de 28 con Haiku), así que Haiku sigue por defecto. Los
costos son precios de lista registrados por cada ejecución; los de GPT-6 y Gemini vienen de tablas de precios de
terceros y se pueden cambiar con `--price-in`/`--price-out`.

**Cifras finales en la colección inicial y en el conjunto sembrado** (Claude Haiku 5.5, configuración por defecto):

| Ejecución | Artículos | Tiempo | Costo | Citas | Resultado |
|---|---|---|---|---|---|
| Colección inicial, la ejecución que muestra el visor | 5 | 120 s en paralelo (82–111 s por artículo) | $0,225 ($0,045 por artículo) | 358 verificadas, 4 eliminadas | 15 Verificadas · 7 Contradichas · 6 No evaluables |
| Colección inicial, código final (respuesta final en dos partes paralelas) | 5 | 126 s en paralelo, **86 s por artículo** de media (62–110 s) | $0,28 ($0,055 por artículo) | 342 verificadas, 8 eliminadas | 17 · 5 · 5 (27 afirmaciones) |
| Conjunto sembrado v3, reglas finales de revisión | 4 | 119 s en paralelo | $0,18 | 1 eliminada | **8 / 8 errores sembrados detectados** |

Cada ejecución varía un poco: la validación anterior a la última encontró 7/8 (falló H8), y los conteos de
afirmaciones cambian en una o dos entre ejecuciones. Partir la respuesta final bajó el tiempo por artículo de 104 s
a 86 s, por unos $0,006 más por artículo; la prueba de errores sembrados se corrió justo antes de ese cambio, y las
búsquedas de errores, que encuentran la mayoría, no cambiaron. Hallazgos destacados de nuestras ejecuciones, todos
con ubicación textual verificada:

* **Strittmatter 1993:** el Z = 2,44 (P = 0,014) no es reproducible. Con las medias y errores estándar del propio
  paper da Z ≈ 5,1, y con los conteos de la Tabla 1, Z ≈ 7,1. Se califica como mayor o crítico según la
  ejecución, y el segundo árbitro lo confirma.
* **Cohen 2018 (CancerSEEK):** el texto dice que el 47 % de los 805 cánceres tenía dos mutaciones; contando la
  Tabla S2 suministrada sale un 27 %.
* **Mathys 2019:** se señala la corrección de los autores (columnas invertidas) y que los recuentos de genes no se
  reproducen exactamente.
* **Meigs 2008:** se reprodujeron desde los CSV los conteos de la Fig. 1B y los estadísticos C de la Tabla 3.
* **Colección:** ningún archivo, cohorte ni identificador se comparte entre papers, así que no se reportan datos
  compartidos ni conflictos falsos.

## Un fallo documentado

**Un error plantado fue encontrado, pero mal ponderado.** Cambiamos en el abstract de Meigs el estadístico C de
0,581 a 0,681. El sistema lo encontró y citó el abstract, la Tabla 3 y el CSV, pero lo calificó como problema
*menor* y dejó la afirmación como *Supported (High)*. Ese número exagera por tres la mejora que reporta el paper.

La causa: el prompt no ligaba la severidad de una inconsistencia numérica a lo que ese número sostiene. Lo
corregimos con dos reglas explícitas y con una calibración determinista de la recomendación. Ahora un problema
mayor obliga al menos a *Minor revision*, y un problema crítico o una afirmación principal no sostenida obliga al
menos a *Major revision*.

**Segundo fallo: un modelo barato perdió su propia evidencia.** En una corrida, Haiku entregó las evidencias de
Parsons sin ninguna cita. El sistema hizo lo seguro: sin ubicación verificable no hay veredicto, así que las 8
afirmaciones bajaron a *Cannot be assessed*. Pero el dossier se quedó sin verificación de evidencia. Ahora la ronda
de reparación también pide citas para todo hallazgo que no las tenga.

**Tercer fallo: nuestra primera regla de etiquetas exageraba.** Al pasar a las tres etiquetas del rubro, la primera
regla convertía en *Contradicted* toda afirmación parcialmente sostenida que tuviera un problema mayor ligado. En los
papers originales, sin errores plantados, eso marcó como contradicha la afirmación de que las mutaciones IDH1 se
asocian a menor edad, por un problema de denominadores del análisis de supervivencia, que no tiene que ver con la
edad. El modelo liga problemas a afirmaciones de forma laxa. La regla final exige una contradicción directa. Con
ella, las afirmaciones ligadas a cinco errores plantados (H1, H2, H4, H5 y H6) siguen saliendo *Contradicted* con
Haiku, y seis con Opus.

Hubo además un fallo operativo: la cuota gratuita de Gemini (unas 20 peticiones por modelo al día) detuvo la
primera corrida completa. Lo resolvimos con una cadena de modelos de respaldo. Después pasamos a Claude Haiku, que
no tiene ese problema.

## Modelos, proveedores y costos

* Proveedor: Anthropic API, con `anthropic` 2.17.0. Variable de entorno: `ANTHROPIC_API_KEY`.
* Modelo: **`claude-haiku-5-5`** en todas las etapas. Esfuerzo medio para la extracción y la revisión, bajo para
  los pasos intermedios. Como máximo 8 ejecuciones de Python por paper.
* Tiempo y costo: ver la tabla de *Resultados*. En resumen, **unos 86–100 s y $0,045–0,055 por artículo** a precio
  de lista, con todas las llamadas incluidas (extracción, reanálisis, dos búsquedas de errores, segundo árbitro y
  resumen de la colección).
* Alternativas: OpenAI (`--provider openai`, `gpt-6-luna`, clave `OPENAI_API_KEY`: 8 / 8 errores sembrados, unos
  $0,03 por paper); Google Gemini (`--provider gemini`, `gemini-3.5-flash`: 8 / 8, unos $0,30 por paper).
* Sin búsqueda web, y el modelo nunca usa la red; el sandbox no la tiene. Lo único de fuera es lo que cita el propio
  artículo (regla 5(a)(ii), según aclaró la organización): el código encuentra los números de acceso, repositorios,
  archivos y suplementos que nombra el artículo, los lista en su dossier con la página donde aparecen y, si la
  carpeta solo trae el PDF, descarga los públicos del archivo que cita el artículo (`--fetch-cited`, con límite de
  tamaño; `off` lo desactiva). Nada busca evaluaciones de otros (regla 5(b)).
