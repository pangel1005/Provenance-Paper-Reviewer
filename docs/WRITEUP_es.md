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
6. **Calibración**: veredictos sin evidencia → *Cannot be assessed*; problemas sin cita → eliminados.
7. **Dossier** con las 7 secciones exigidas (problemas documentados separados de información faltante).
8. **Resumen de colección**: solapamientos deterministas (mismos archivos por hash, mismas cohortes o
   identificadores de repositorio) + síntesis de conflictos, datos compartidos y evidencia que falta.

## Decisiones de diseño

* **Python en lugar de "razonar" números**: los LLM se equivocan con la aritmética; el código no.
* **Un solo comando** (`python run_review.py --collection ... --out ...`), sin pasos manuales.
* **Proveedor intercambiable**: Gemini (por defecto) o Claude; cadena de modelos de respaldo cuando un modelo
  agota su cuota.
* **Siempre hay dossier**: si algo falla, se escribe uno de respaldo (un dossier faltante anula la colección).

## Resultados

(ver README, secciones 4–6: resultados en la colección inicial, recall en errores plantados, tiempo y costo)

## Un fallo documentado

(ver README, sección 5)

## Modelos, proveedores y costos

(ver README, sección 6)
