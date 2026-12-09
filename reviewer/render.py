"""Markdown rendering of dossiers and the collection summary (English, or Spanish when the review is)."""
from __future__ import annotations

from . import prompts

# fixed text of the Markdown files; only Spanish needs a table, English is the key itself
_ES = {
    "_no verifiable source location_": "_sin ubicación verificable en las fuentes_",
    "\n### Resources the paper cites\n\n*Found by code in the paper's own text (rule 5(a)(ii)); "
    "the status says whether a file in the paper folder carries the identifier.*\n\n":
        "\n### Recursos que cita el artículo\n\n*Encontrados por código en el propio texto del artículo (regla 5(a)(ii)); "
        "el estado dice si algún archivo de la carpeta lleva su identificador.*\n\n",
    "in folder": "en la carpeta", "fetched": "descargado del archivo público que cita", "not found by name": "ningún archivo lleva su nombre",
    "not supplied": "no aportado", "public": "público", "controlled": "acceso controlado", "registration": "requiere cuenta",
    "on request": "a petición", "publisher": "editorial", "GEO dataset": "datos en GEO", "sequence archive": "archivo de secuencias",
    "ArrayExpress dataset": "datos en ArrayExpress", "proteomics dataset": "datos de proteómica",
    "dbGaP study (controlled access)": "estudio dbGaP (acceso controlado)", "EGA dataset (controlled access)": "datos EGA (acceso controlado)",
    "Synapse dataset (account required)": "datos en Synapse (requiere cuenta)", "code repository": "repositorio de código",
    "Zenodo archive": "archivo en Zenodo", "Figshare archive": "archivo en Figshare", "Dryad archive": "archivo en Dryad",
    "OSF project": "proyecto OSF", "supplementary materials": "materiales suplementarios",
    "available from the authors on request": "disponible a petición de los autores",
    "detail": "detalle",
    "# Review dossier — {pid}\n": "# Dossier de revisión — {pid}\n",
    "> **Pipeline error:** {err}. Parts of this dossier are defaults; see `error.txt`.\n":
        "> **Error del proceso:** {err}. Partes de este dossier son valores por defecto; ver `error.txt`.\n",
    "> **Warning:** {w}\n": "> **Aviso:** {w}\n",
    "## 1. Summary\n": "## 1. Resumen\n",
    "*Design:* {a}  \n*Sample:* {b}  \n*Data sources:* {c}\n": "*Diseño:* {a}  \n*Muestra:* {b}  \n*Fuentes de datos:* {c}\n",
    "## 2. Main claims\n": "## 2. Afirmaciones principales\n",
    "**{id}** ({imp}). {st}  \n*Reported:* {rep}\n": "**{id}** ({imp}). {st}  \n*Informado:* {rep}\n",
    "\n*Corrections/errata supplied:* {x}\n": "\n*Correcciones o erratas aportadas:* {x}\n",
    "\n## 3. Evidence check\n": "\n## 3. Comprobación de las pruebas\n",
    "Labels: **Verified** = the supplied materials (text, tables, data, our re-analysis) support the claim · "
    "**Contradicted** = they contradict it, or a documented problem or failed reproduction undermines it · "
    "**Cannot be assessed** = the evidence needed is not in the supplied materials. The detail in brackets is "
    "our finer four-level verdict: a *Partially supported* claim is Contradicted when the review documents "
    "something against it, otherwise Verified with the caveat stated.\n\n":
        "Etiquetas: **Verificada** = los materiales aportados (texto, tablas, datos, nuestro reanálisis) respaldan la "
        "afirmación · **Contradicha** = la contradicen, o un problema documentado o una reproducción fallida la "
        "socava · **No evaluable** = las pruebas necesarias no están en los materiales aportados. El detalle entre "
        "paréntesis es nuestro veredicto de cuatro niveles: una afirmación *respaldada en parte* es Contradicha cuando "
        "la revisión documenta algo en su contra; si no, Verificada con la salvedad indicada.\n\n",
    "| Claim | Label | Confidence | Basis |\n|---|---|---|---|\n": "| Afirmación | Etiqueta | Confianza | Motivo |\n|---|---|---|---|\n",
    "\n### {id} — {lab} ({conf} confidence)\n{rat}\n": "\n### {id} — {lab} (confianza {conf})\n{rat}\n",
    "\n## 4. Data and code check\n": "\n## 4. Comprobación de datos y código\n",
    "Verified (reproduced)": "Verificado (reproducido)", "Failed / mismatched": "Fallido o no coincide",
    "Could not be run or checked": "No se pudo ejecutar ni comprobar",
    "- none\n": "- ninguno\n",
    "- {d} — *reason:* {r}\n": "- {d} — *motivo:* {r}\n",
    "- {d}{ids} — reported: `{a}`; reproduced: `{b}`\n": "- {d}{ids} — informado: `{a}`; reproducido: `{b}`\n",
    "\nReproduction scripts and outputs: `repro/` ({n} steps; each `step_NN.py` re-runs with "
    "`PAPER_DIR=<paper folder> python step_NN.py`).\n":
        "\nScripts de reproducción y sus salidas: `repro/` ({n} pasos; cada `step_NN.py` se vuelve a ejecutar con "
        "`PAPER_DIR=<carpeta del artículo> python step_NN.py`).\n",
    "\n## 5. Reporting gaps\n\n### 5a. Documented problems\n": "\n## 5. Carencias del informe\n\n### 5a. Problemas documentados\n",
    "- none documented\n": "- ninguno documentado\n",
    " *(confirmed by an independent second check)*": " *(confirmado por una segunda comprobación independiente)*",
    " *(severity lowered by an independent second check)*": " *(gravedad rebajada por una segunda comprobación independiente)*",
    " (affects {ids})": " (afecta a {ids})",
    "\n*Automated numeric checks (deterministic recomputation from the text):*\n":
        "\n*Comprobaciones numéricas automáticas (recálculo determinista a partir del texto):*\n",
    "\n### 5b. Missing information\n": "\n### 5b. Información que falta\n",
    "- none noted\n": "- ninguna señalada\n",
    "- {item} — *why it matters:* {why}\n": "- {item} — *por qué importa:* {why}\n",
    "\n## 6. Questions for the authors\n": "\n## 6. Preguntas para los autores\n",
    "\n## 7. Recommendation\n\n**{dec}** — confidence: **{conf}**\n\n{rat}\n":
        "\n## 7. Recomendación\n\n**{dec}** — confianza: **{conf}**\n\n{rat}\n",
    "\n---\n*Traceability: {v} citations verified verbatim against the source files; {r} rejected and removed (see "
    "`citation_audit.json`). Page numbers are PDF page indices. Run: {s} s, model(s) {m}, est. cost ${c:.3f}.*\n":
        "\n---\n*Trazabilidad: {v} citas verificadas literalmente contra los archivos fuente; {r} rechazadas y "
        "eliminadas (ver `citation_audit.json`). Los números de página son índices de página del PDF. Ejecución: {s} s, "
        "modelo(s) {m}, costo estimado ${c:.3f}.*\n",
    "\n*Post-processing notes:* ": "\n*Notas del posprocesado:* ",
    "# Collection summary\n\n": "# Resumen de la colección\n\n",
    "| Paper | Recommendation | Verified | Contradicted | Cannot be assessed | Problems |\n|---|---|---|---|---|---|\n":
        "| Artículo | Recomendación | Verificadas | Contradichas | No evaluables | Problemas |\n|---|---|---|---|---|---|\n",
    "\n## Overview\n{x}\n": "\n## Panorama\n{x}\n",
    "\n## Conflicting findings across papers\n": "\n## Hallazgos en conflicto entre artículos\n",
    " (papers: {ids})": " (artículos: {ids})",
    "- none identified\n": "- ninguno identificado\n",
    "\n## Studies that share data or resources\n": "\n## Estudios que comparten datos o recursos\n",
    "\n*Deterministic overlap detection (identical file hashes, cohort names and accession IDs that appear in "
    "more than one paper):*\n":
        "\n*Detección determinista de solapamientos (huellas de archivo idénticas, nombres de cohortes e "
        "identificadores de acceso que aparecen en más de un artículo):*\n",
    "- no data file, cohort name or accession ID appears in more than one paper\n":
        "- ningún archivo de datos, nombre de cohorte ni identificador de acceso aparece en más de un artículo\n",
    "\n## Common weaknesses\n": "\n## Debilidades comunes\n",
    "\n## Further evidence needed\n": "\n## Pruebas adicionales necesarias\n",
    "\n---\n*Run: {s} s total, est. cost ${c:.3f}, {n} papers, model(s) {m}.*\n":
        "\n---\n*Ejecución: {s} s en total, costo estimado ${c:.3f}, {n} artículos, modelo(s) {m}.*\n",
}
# the schema's fixed choices, shown with their Spanish names
_ES_WORDS = {
    "Verified": "Verificada", "Contradicted": "Contradicha", "Cannot be assessed": "No evaluable",
    "Supported": "respaldada", "Partially supported": "respaldada en parte", "Not supported": "no respaldada",
    "Accept": "Aceptar", "Minor revision": "Revisión menor", "Major revision": "Revisión mayor", "Reject": "Rechazar",
    "High": "alta", "Medium": "media", "Low": "baja", "primary": "principal", "secondary": "secundaria",
    "critical": "crítico", "major": "grave", "minor": "menor",
    "supports": "respalda", "contradicts": "contradice", "limits": "limita", "context": "contexto",
    "methods": "métodos", "statistics": "estadística", "results": "resultados", "internal inconsistency": "inconsistencia interna",
    "data": "datos", "code": "código", "figures/tables": "figuras y tablas",
    "interpretation/overclaiming": "interpretación exagerada", "correction/erratum": "corrección o errata",
}


def _t(text: str, **kw) -> str:
    if prompts.LANG == "es":
        text = _ES.get(text, text)
    return text.format(**kw) if kw else text


def _w(word: str) -> str:
    """A schema choice (label, verdict, decision, level, severity...) in the review's language."""
    return _ES_WORDS.get(word, word) if prompts.LANG == "es" else word


def fmt_cite(c: dict) -> str:
    parts = [c.get("paper_id", "")]
    src = c.get("source", "")
    parts.append(src)
    if c.get("page"):
        parts.append(f"p. {c['page']}")
    sec, loc_ = (c.get("section") or ""), (c.get("locator") or "")
    if (sec and len(sec) >= 4 and src.lower().endswith(".pdf") and sec != "Front matter"
            and sec.lower() not in loc_.lower()):
        parts.append(f"§ {sec}")
    if c.get("locator"):
        parts.append(c["locator"])
    loc = " · ".join(p for p in parts if p)
    q = (c.get("quote") or "").replace("\n", " ").strip()
    if len(q) > 220:
        q = q[:217] + "..."
    return f"[{loc}]" + (f" “{q}”" if q else "")


def cites(cs: list, indent: str = "  ") -> str:
    if not cs:
        return f"{indent}- {_t('_no verifiable source location_')}\n"
    return "".join(f"{indent}- {fmt_cite(c)}\n" for c in cs)


RUBRIC_LABEL = {"Supported": "Verified", "Not supported": "Contradicted", "Cannot be assessed": "Cannot be assessed"}


def rubric_label(e: dict) -> str:
    """The judging rubric's label (Verified / Contradicted / Cannot be assessed), set by
    pipeline.assign_rubric_labels; older dossiers without it fall back to the plain mapping."""
    return e.get("label") or RUBRIC_LABEL.get(e.get("verdict", ""), e.get("verdict", ""))


def verdict_label(e: dict) -> str:
    """'Contradicted (detail: Partially supported)': the rubric label first, our finer verdict when it differs."""
    lab, v = rubric_label(e), e.get("verdict", "")
    return _w(lab) if not v or RUBRIC_LABEL.get(v) == lab else f"{_w(lab)} ({_t('detail')}: {_w(v)})"


def render_dossier(d: dict) -> str:
    r = d.get("review", {})
    L = [_t("# Review dossier — {pid}\n", pid=d["paper_id"])]
    if d.get("error"):
        L.append(_t("> **Pipeline error:** {err}. Parts of this dossier are defaults; see `error.txt`.\n", err=d["error"]))
    for w in d.get("ingest_warnings") or []:
        L.append(_t("> **Warning:** {w}\n", w=w))

    L.append(_t("## 1. Summary\n"))
    L.append((d.get("summary") or "").strip() + "\n")
    st = d.get("study") or {}
    if st:
        L.append(_t("*Design:* {a}  \n*Sample:* {b}  \n*Data sources:* {c}\n", a=st.get("design", ""),
                    b=st.get("population_and_sample_size", ""), c="; ".join(st.get("data_sources", []))))

    L.append(_t("## 2. Main claims\n"))
    for c in d.get("claims", []):
        L.append(_t("**{id}** ({imp}). {st}  \n*Reported:* {rep}\n", id=c["id"], imp=_w(c.get("importance", "")),
                    st=c["statement"], rep=c.get("reported_numbers", "")))
        L.append(cites(c.get("citations", [])))
    if d.get("corrections_or_errata") and d["corrections_or_errata"].lower() not in ("none", "none supplied"):
        L.append(_t("\n*Corrections/errata supplied:* {x}\n", x=d["corrections_or_errata"]))

    L.append(_t("\n## 3. Evidence check\n"))
    L.append(_t("Labels: **Verified** = the supplied materials (text, tables, data, our re-analysis) support the claim · "
                "**Contradicted** = they contradict it, or a documented problem or failed reproduction undermines it · "
                "**Cannot be assessed** = the evidence needed is not in the supplied materials. The detail in brackets is "
                "our finer four-level verdict: a *Partially supported* claim is Contradicted when the review documents "
                "something against it, otherwise Verified with the caveat stated.\n\n"))
    L.append(_t("| Claim | Label | Confidence | Basis |\n|---|---|---|---|\n"))
    for e in r.get("evidence_check", []):
        L.append(f"| {e.get('claim_id', '')} | **{verdict_label(e)}** | {_w(e.get('confidence', ''))} | "
                 f"{e.get('label_basis', '')} |\n")
    for e in r.get("evidence_check", []):
        L.append(_t("\n### {id} — {lab} ({conf} confidence)\n{rat}\n", id=e.get("claim_id", ""), lab=verdict_label(e),
                    conf=_w(e.get("confidence", "")), rat=e.get("rationale", "")))
        for x in e.get("evidence", []):
            L.append(f"- *{_w(x.get('effect', ''))}:* {x.get('finding', '')}\n")
            L.append(cites(x.get("citations", []), "    "))

    L.append(_t("\n## 4. Data and code check\n"))
    dcc = r.get("data_code_check", {})
    for key, title in (("verified", "Verified (reproduced)"), ("failed", "Failed / mismatched"), ("not_run", "Could not be run or checked")):
        items = dcc.get(key, [])
        L.append(f"\n**{_t(title)}** ({len(items)})\n\n")
        if not items:
            L.append(_t("- none\n"))
        for x in items:
            if key == "not_run":
                L.append(_t("- {d} — *reason:* {r}\n", d=x["description"], r=x.get("reason", "")))
            else:
                ids = ", ".join(x.get("claim_ids", []))
                L.append(_t("- {d}{ids} — reported: `{a}`; reproduced: `{b}`\n", d=x["description"],
                            ids=f" ({ids})" if ids else "", a=x.get("reported_value", ""), b=x.get("reproduced_value", "")))
            L.append(cites(x.get("citations", []), "    "))
    steps = d.get("reproduction_steps", [])
    if steps:
        L.append(_t("\nReproduction scripts and outputs: `repro/` ({n} steps; each `step_NN.py` re-runs with "
                    "`PAPER_DIR=<paper folder> python step_NN.py`).\n", n=len(steps)))
    res = d.get("cited_resources") or []
    if res:
        L.append(_t("\n### Resources the paper cites\n\n*Found by code in the paper's own text (rule 5(a)(ii)); "
                    "the status says whether a file in the paper folder carries the identifier.*\n\n"))
        for x in res:
            files = ", ".join(f"`{f}`" for f in (x.get("in_folder") or [])[:3])
            L.append(f"- **{x['kind']} {x['id']}** ({_t(x.get('label', ''))}, {_t(x.get('access', ''))}): "
                     f"{_t(x.get('status', ''))}{(' — ' + files) if files else ''}\n")
            if x.get("citation"):
                L.append(cites([x["citation"]], "    "))

    L.append(_t("\n## 5. Reporting gaps\n\n### 5a. Documented problems\n"))
    probs = r.get("documented_problems", [])
    if not probs:
        L.append(_t("- none documented\n"))
    for p in sorted(probs, key=lambda p: ["critical", "major", "minor"].index(p.get("severity", "minor")) if p.get("severity") in ("critical", "major", "minor") else 3):
        ids = ", ".join(p.get("claim_ids", []))
        ver = (p.get("verification") or {}).get("verdict")
        tag = _t({"confirmed": " *(confirmed by an independent second check)*", "overstated": " *(severity lowered by an independent second check)*"}.get(ver, ""))
        aff = _t(" (affects {ids})", ids=ids) if ids else ""
        L.append(f"- **[{_w(p.get('severity', ''))}] {_w(p.get('category', ''))}** {p['problem']}{aff}{tag}\n")
        L.append(cites(p.get("citations", []), "    "))
    autos = d.get("automated_checks", [])
    if autos:
        L.append(_t("\n*Automated numeric checks (deterministic recomputation from the text):*\n"))
        for h in autos:
            L.append(f"- {h['check']} ({h['severity']}): {h['detail']}\n    - {fmt_cite(h['citation'])}\n")
    L.append(_t("\n### 5b. Missing information\n"))
    miss = r.get("missing_information", [])
    if not miss:
        L.append(_t("- none noted\n"))
    for m in miss:
        L.append(_t("- {item} — *why it matters:* {why}\n", item=m["item"], why=m.get("why_it_matters", "")))
        if m.get("citations"):
            L.append(cites(m["citations"], "    "))

    L.append(_t("\n## 6. Questions for the authors\n"))
    for i, q in enumerate(r.get("questions_for_authors", []), start=1):
        L.append(f"{i}. {q['question']}\n")
        if q.get("citations"):
            L.append(cites(q["citations"], "    "))

    rec = r.get("recommendation", {})
    L.append(_t("\n## 7. Recommendation\n\n**{dec}** — confidence: **{conf}**\n\n{rat}\n", dec=_w(rec.get("decision", "")),
                conf=_w(rec.get("confidence", "")), rat=rec.get("rationale", "")))

    run = d.get("run", {})
    L.append(_t("\n---\n*Traceability: {v} citations verified verbatim against the source files; {r} rejected and removed (see "
                "`citation_audit.json`). Page numbers are PDF page indices. Run: {s} s, model(s) {m}, est. cost ${c:.3f}.*\n",
                v=run.get("citations_verified", 0), r=run.get("citations_rejected", 0), s=run.get("seconds", ""),
                m=", ".join(f"{m} ×{n}" for m, n in (run.get("models_used") or {}).items()) or run.get("model", ""),
                c=run.get("usage", {}).get("cost_usd", 0)))
    if d.get("postprocessing_notes"):
        L.append(_t("\n*Post-processing notes:* ") + "; ".join(d["postprocessing_notes"]) + "\n")
    return "".join(L)


def render_collection(c: dict, dossiers: list, overlaps: dict, run: dict) -> str:
    L = [_t("# Collection summary\n\n")]
    L.append(_t("| Paper | Recommendation | Verified | Contradicted | Cannot be assessed | Problems |\n|---|---|---|---|---|---|\n"))
    for d in dossiers:
        ev = d.get("review", {}).get("evidence_check", [])
        cnt = lambda v: sum(1 for e in ev if rubric_label(e) == v)  # noqa: E731
        rec = d.get("review", {}).get("recommendation", {})
        L.append(f"| {d['paper_id']} | {_w(rec.get('decision', ''))} ({_w(rec.get('confidence', ''))}) | {cnt('Verified')} | "
                 f"{cnt('Contradicted')} | {cnt('Cannot be assessed')} | "
                 f"{len(d.get('review', {}).get('documented_problems', []))} |\n")
    L.append(_t("\n## Overview\n{x}\n", x=c.get("overview", "")))
    L.append(_t("\n## Conflicting findings across papers\n"))
    for x in c.get("conflicting_findings", []) or []:
        ids = _t(" (papers: {ids})", ids=", ".join(x.get("paper_ids", [])))
        L.append(f"- {x['description']}{ids}\n{cites(x.get('citations', []), '    ')}")
    if not c.get("conflicting_findings"):
        L.append(_t("- none identified\n"))
    L.append(_t("\n## Studies that share data or resources\n"))
    for x in c.get("shared_data", []) or []:
        L.append(f"- **{x['resource']}** — {', '.join(x.get('paper_ids', []))}: {x.get('evidence', '')}\n{cites(x.get('citations', []), '    ')}")
    if not c.get("shared_data"):
        L.append(_t("- none identified\n"))
    L.append(_t("\n*Deterministic overlap detection (identical file hashes, cohort names and accession IDs that appear in "
                "more than one paper):*\n"))
    if not overlaps:
        L.append(_t("- no data file, cohort name or accession ID appears in more than one paper\n"))
    oc = c.get("overlap_citations") or {}
    for k, v in overlaps.items():
        L.append(f"- {k}: {', '.join(v)}\n{cites(oc.get(k, []), '    ')}")
    L.append(_t("\n## Common weaknesses\n"))
    for x in c.get("common_weaknesses", []) or []:
        L.append(f"- {x['issue']} ({', '.join(x.get('paper_ids', []))})\n{cites(x.get('citations', []), '    ')}")
    if not c.get("common_weaknesses"):
        L.append(_t("- none identified\n"))
    L.append(_t("\n## Further evidence needed\n"))
    for x in c.get("further_evidence_needed", []) or []:
        L.append(f"- {x['need']} ({', '.join(x.get('paper_ids', []))})\n")
        if x.get("citations"):
            L.append(cites(x["citations"], "    "))
    models = run.get("models_used") or {}
    L.append(_t("\n---\n*Run: {s} s total, est. cost ${c:.3f}, {n} papers, model(s) {m}.*\n", s=run.get("seconds", ""),
                c=run.get("cost_usd", 0), n=run.get("papers", 0),
                m=", ".join(f"{m} ×{n}" for m, n in models.items()) or run.get("model", "")))
    return "".join(L)
