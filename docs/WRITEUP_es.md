# Revisor de papers trazable — Writeup (borrador)

> Borrador para la pestaña *Writeups* de Kaggle. Enlaces: repositorio de GitHub (*Project links*) y video.

## El problema que atacamos

Los revisores no tienen tiempo de re-ejecutar el código ni verificar cada número, y sus reseñas rara vez dicen
*dónde* está la evidencia. Nuestro sistema hace las dos cosas: **rehace los análisis** con los datos
suministrados y **demuestra cada afirmación con una cita verificada por código**.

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

## Cómo funciona (8 etapas)

1. **Ingesta**: texto por página con secciones y leyendas de tablas/figuras; tablas con coordenadas de hoja de
   cálculo; objetos R (`.rda`); código numerado; hash SHA-256 de cada archivo. Los fragmentos de texto editados
   dentro del PDF se reubican en su párrafo (si no, la extracción los saca de su frase — justo lo que pasa con
   errores plantados).
2. **Chequeos deterministas** (sin modelo): porcentajes `a/b (p%)`, estimador dentro de su IC 95 %, simetría del
   IC en escala log, P recalculado desde el IC, y estadísticos χ²/t/F/z → P (estilo *statcheck*).
3. **Extracción de afirmaciones** (LLM, salida JSON estructurada): resumen ≤150 palabras, 4–8 afirmaciones
   principales con sus números y citas.
4. **Agente de reproducción** (LLM + Python): herramienta `run_python` en un proceso aislado y sin red; carga los
   datos, recalcula y compara (`REPORTADO x | REPRODUCIDO y | COINCIDE`). Cada paso queda guardado como
   `repro/step_NN.py` + salida, y se vuelve evidencia citable.
5. **Verificador de citas** + una ronda de reparación.
6. **Calibración**: veredictos sin evidencia → *Cannot be assessed*; problemas sin cita → eliminados; la
   recomendación no puede contradecir los hallazgos (p. ej. un problema mayor → al menos *Minor revision*), y una
   afirmación con un problema grave o una reproducción fallida no puede quedar como *Supported*.
7. **Dossier** con las 7 secciones exigidas (problemas documentados separados de información faltante).
8. **Resumen de colección**: solapamientos deterministas (mismos archivos por hash, mismas cohortes o
   identificadores de repositorio) + síntesis de conflictos, datos compartidos y evidencia que falta.

## Visor de resultados

Cada corrida genera además `index.html`, un visor que funciona sin conexión. Al hacer clic en cualquier cita se
abre la evidencia misma: la página del PDF con el pasaje resaltado, las filas de la tabla con la celda citada, o el
script de reproducción con la línea marcada. Así un juez puede comprobar cada hallazgo en segundos.

## Decisiones de diseño

* **Python en lugar de "razonar" números**: los LLM se equivocan con la aritmética; el código no.
* **Un solo comando** (`python run_review.py --collection ... --out ...`), sin pasos manuales. Con `--check` los
  jueces pueden verificar en 20 s, sin clave, que el sistema lee todos los archivos de su colección.
* **Costo controlado**: razonamiento alto para extraer afirmaciones y escribir la revisión, medio para los pasos
  intermedios que solo escriben el siguiente script; todos los papers en paralelo.
* **Proveedor intercambiable**: Gemini (por defecto) o Claude; cadena de modelos de respaldo cuando un modelo
  agota su cuota.
* **Cualquier área científica**: PDF, CSV/Excel, Stata, SPSS, Parquet, datos de R, Word, código y ZIP; el
  sandbox trae SciPy, statsmodels, scikit-learn y lifelines para rehacer regresiones, curvas ROC y supervivencia.
* **Siempre hay dossier**: si algo falla, se escribe uno de respaldo (un dossier faltante anula la colección).

## Resultados

**Prueba con errores plantados (recall).** Plantamos 5 errores en copias de 2 papers, del tipo que plantan los
jueces: un número cambiado en el abstract, un CSV que contradice la leyenda de una figura, un número del texto
distinto al de la leyenda, un IC 95 % incompatible con su P, y un conteo que contradice la propia redacción del
paper. **El sistema detectó los 5**, con 115 citas verificadas y 0 rechazadas.

**Colección inicial (5 papers).** 129 citas verificadas y 0 rechazadas en los dossiers, más 8 verificadas en el
resumen de colección. Hallazgos destacados, todos con ubicación textual verificada:

* **Strittmatter 1993:** el abstract reporta Z = 2,44, P = 0,014. Recalculado desde las frecuencias y tamaños
  muestrales que el propio paper reporta, da Z ≈ 4,9, P ≈ 1e-6. La dirección se mantiene, pero el estadístico
  impreso no es reproducible.
* **Cohen 2018 (CancerSEEK):** el texto dice que se detectaron dos mutaciones en el 47 % de los 805 cánceres; al
  contar la Tabla S2 suministrada sale 27 %.
* **Mathys 2019:** la corrección de los autores indica columnas invertidas en la Tabla S2. Se marca como problema
  mayor y los conteos de la Fig. 2b no se reproducen exactamente.
* **Meigs 2008:** se reprodujeron los conteos de la Fig. 1B y los estadísticos C de la Tabla 3 desde los CSV.
* **Colección:** ningún archivo, cohorte ni identificador de repositorio se comparte entre papers, así que no se
  reportan datos compartidos. Los dos papers de Alzheimer abordan preguntas distintas y no se presentan como
  conflictivos.

## Un fallo documentado

**Un error plantado fue encontrado, pero mal ponderado.** Cambiamos en el abstract de Meigs el estadístico C de
0,581 a 0,681. El sistema lo encontró y citó el abstract, la Tabla 3 y el CSV, pero lo calificó como problema
*menor* y dejó la afirmación como *Supported (High)*. Ese número exagera por tres la mejora que reporta el paper.

La causa: el prompt no ligaba la severidad de una inconsistencia numérica a lo que ese número sostiene. Lo
corregimos con dos reglas explícitas y con una calibración determinista de la recomendación. Ahora un problema
mayor obliga al menos a *Minor revision*, y un problema crítico o una afirmación principal no sostenida obliga al
menos a *Major revision*.

Hubo además un fallo operativo: la cuota gratuita de Gemini (unas 20 peticiones por modelo al día) detuvo la
primera corrida completa. La resolvimos con una cadena de modelos de respaldo que cambia de modelo a mitad de la
revisión.

## Modelos, proveedores y costos

* Proveedor: Google Gemini API, nivel gratuito, con `google-genai` 3.7.0.
* Modelo principal: `gemini-4-hydrogen`. Respaldos: `gemini-3.6-flash`, `3.5-flash`, `3.8-flash`, `3.7-flash` y
  `3.1-flash-lite`.
* Opcional: Anthropic `claude-opus-5-5`.
* Colección inicial: 1 476 s (24,6 min) de reloj para los 5 papers en paralelo, 1,13 M tokens de entrada y
  0,17 M de salida.
* Costo: **$0 facturado** (nivel gratuito). Al precio de lista de `gemini-4-hydrogen` ($1,50 / $7,50 por millón
  de tokens de entrada / salida) serían unos **$3,02 por colección, $0,60 por paper** (entre $0,30 y $0,77).
* Tiempo por paper: entre 314 y 1 142 s, casi todo espera por los límites del nivel gratuito. Con una clave de
  pago y todos los papers en paralelo, la colección debería tardar lo que tarde el paper más lento (estimado
  5–10 minutos; no pudimos medirlo).
* Sin búsqueda web ni recuperación externa.
