# Resultados de las pruebas · Test results

Las cifras medidas de cada prueba, sacadas directamente de las ejecuciones guardadas (`resultados.json` tiene los
mismos datos en JSON). No incluye los dossiers, porque citan los artículos del concurso y las reglas no permiten
redistribuirlos: para verlos, corre la revisión (o repite la ejecución grabada, sin clave) como dice el
[README](../README.md).

*The measured numbers of every test, taken from the saved runs (`resultados.json` holds the same data). The dossiers
are not included because they quote the competition papers; to see them, run the review or replay the recorded run
(see the [README](../README.en.md)).*

## 1. Colección inicial · Starter collection (5 artículos / papers)

| Ejecución / Run | Artículos | Tiempo / Time | Costo / Cost | Verified · Contradicted · Cannot be assessed | Citas verificadas / eliminadas |
|---|---|---|---|---|---|
| Claude Haiku 5.5 · ejecución mostrada en el visor / showcase run | 5 | 120 s | $0.22 | 15 · 7 · 6 | 358 / 4 |
| Claude Haiku 5.5 · código final / final code | 5 | 135 s | $0.22 | 19 · 8 · 1 | 324 / 0 |
| GPT-6 Luna | 5 | 132 s | $0.16 | 24 · 2 · 1 | 306 / 14 |
| GPT-6 Luna · ejecución grabada / recorded run | 5 | 133 s | $0.12 | 24 · 2 · 1 | 356 / 13 |

* **Auditoría sin modelo / Audit with no model** (`--audit`, ejecución mostrada en el visor): 366 de 366 citas
  encontradas otra vez en su archivo (362 palabra por palabra, 4 tras normalizar guiones y saltos de línea).
* **Repetición sin clave / Replay with no key** (`--replay`, ejecución grabada con GPT-6 Luna): 61 de 61 respuestas
  del modelo usadas, los 5 dossiers y el resumen idénticos, 40 s, $0.

## 2. Errores sembrados · Planted errors (v3: 8 errores difíciles en copias de 4 artículos)

Sembramos 8 errores en copias de los artículos (`evaluation/planted_v3.json`) y medimos cuántos encuentra cada
configuración. *We planted 8 errors in copies of the papers and measured how many each configuration finds.*

| Configuración / Configuration | Encontrados / Found | Graduados «mayor» | No encontrados / Missed | Tiempo / Time | Costo / Cost |
|---|---|---|---|---|---|
| Claude Haiku 5.5 · run A | **8 / 8** | 8 | – | 134 s | $0.21 |
| Claude Haiku 5.5 · run B | **8 / 8** | 8 | – | 152 s | $0.18 |
| Claude Haiku 5.5 · run C | **7 / 8** | 7 | H8 | 116 s | $0.19 |
| Claude Haiku 5.5 · run D (código final / final code) | **8 / 8** | 7 | – | 119 s | $0.18 |
| Claude Sonnet 5.5 | **8 / 8** | 8 | – | 94 s | $2.88 |
| Claude Opus 5.5 | **8 / 8** | 8 | – | 185 s | $6.51 |
| GPT-6 Luna | **8 / 8** | 8 | – | 134 s | $0.15 |
| Gemini 3.5 Flash | **8 / 8** | 8 | – | 145 s | $1.21 |
| Haiku + Sonnet (2.º revisor / second referee) | **7 / 8** | 7 | H3 | 263 s | $0.71 |
| Haiku + Opus (2.º revisor / second referee) | **7 / 8** | 7 | H3 | 140 s | $0.41 |
| Haiku + Sonnet + Opus (--preset max) | **8 / 8** | 8 | – | 204 s | $0.91 |

Los errores sembrados / *The planted errors*:

| ID | Artículo / Paper | Tipo / Type |
|---|---|---|
| H1 | 01_Meigs_2008_Type_2_Diabetes | within-text inconsistency (Results vs Discussion and odds ratio 1.12) |
| H2 | 01_Meigs_2008_Type_2_Diabetes | sample size inconsistency in the body |
| H3 | 01_Meigs_2008_Type_2_Diabetes | causal overclaim from an observational cohort |
| H4 | 02_Cohen_2018_CancerSEEK | text vs supplied data (wrong category named) |
| H5 | 04_Parsons_2008_Glioblastoma | number contradicts its own sentence (direction) and Table 4 |
| H6 | 04_Parsons_2008_Glioblastoma | unit error that reverses the conclusion |
| H7 | 01_Meigs_2008_Type_2_Diabetes | decision error: significance claimed with P > 0.05 |
| H8 | 05_Mathys_2019_Alzheimers_Single_Cell | internal logical contradiction |

**Conclusión / Conclusion.** Todos los modelos encuentran los 8 errores; Claude Haiku 5.5 lo hace por una fracción
del costo, así que es el modelo por defecto. Un modelo grande como segundo revisor lo hizo peor: descartó un error
real (H3). *Every model finds the 8 errors; Haiku does it for a fraction of the cost, so it is the default. A bigger
model as second referee did worse: it discarded a real error (H3).*
