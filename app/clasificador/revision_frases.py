"""Revisión final de texto abierto: la IA no toca sujeto, verbo, CD de catálogo ni conectores."""

from __future__ import annotations

import logging
import re
from typing import Any

from app.clasificador.grammar_helpers import construir_frase_completa, recortar_en_limite
from app.clasificador.llm_cliente import completar_json
from app.interfaces.http.v2.schemas import ActuacionGeneradaDTO

logger = logging.getLogger(__name__)

_SYSTEM = (
    "Eres un revisor de frases judiciales SVP. "
    "Solo puedes corregir texto abierto cortado, duplicado o agramatical. "
    "Prohibido cambiar sujeto, tipo de documento, verbo, complemento directo de catálogo, "
    "conector, regla o antecedente. Responde solo JSON."
)


def _catalogo_fijo(texto_final: str, verbo: str, tipo: str) -> str:
    cabeza = f"MEDIANTE {tipo} {verbo}".upper()
    up = (texto_final or "").upper()
    i = up.find(cabeza)
    if i == -1:
        return ""
    return (texto_final or "")[: i + len(cabeza)].strip()


def revisar_actuaciones_con_ia(
    actuaciones: list[ActuacionGeneradaDTO],
    textos_por_documento: dict[str, str],
) -> list[ActuacionGeneradaDTO]:
    if not actuaciones:
        return actuaciones
    por_doc: dict[str, list[ActuacionGeneradaDTO]] = {}
    for act in actuaciones:
        doc = str((act.trace or {}).get("documento") or "")
        por_doc.setdefault(doc, []).append(act)

    corregidas: dict[int, ActuacionGeneradaDTO] = {}
    for doc, filas in por_doc.items():
        texto_doc = (textos_por_documento.get(doc) or "")[:12000]
        if not texto_doc:
            continue
        payload = []
        for act in filas:
            trace = act.trace or {}
            payload.append(
                {
                    "id_local": act.id_local,
                    "texto_final": act.texto_final,
                    "verbo": trace.get("verbo"),
                    "tipo_documento": trace.get("tipo_documento"),
                    "cd": trace.get("cd"),
                    "cd_catalogo": act.id_complemento_directo is not None,
                    "ci": act.complemento_indirecto_text or "",
                }
            )
        prompt = (
            "Documento completo:\n"
            f"{texto_doc}\n\n"
            "Actuaciones:\n"
            f"{payload}\n\n"
            "Devuelve JSON {\"actuaciones\":[{\"id_local\":1,\"cd_abierto\":null,\"ci\":null}]}.\n"
            "cd_abierto solo si cd_catalogo es false y el CD abierto está cortado o mal escrito.\n"
            "ci solo si el complemento indirecto está cortado, duplica el CD o no cierra la frase.\n"
            "Si la actuación ya está bien, deja cd_abierto y ci en null.\n"
            "No inventes montos, facturas ni pagarés que no estén en el documento.\n"
            "No cambies sujeto, verbo, tipo, CD de catálogo ni conector."
        )
        try:
            data = completar_json(_SYSTEM, prompt)
        except Exception:
            logger.exception("Revisión IA de frases falló documento=%s", doc)
            continue
        items = data.get("actuaciones") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        por_id = {int(a.id_local): a for a in filas if a.id_local is not None}
        for item in items:
            if not isinstance(item, dict) or item.get("id_local") is None:
                continue
            try:
                lid = int(item["id_local"])
            except (TypeError, ValueError):
                continue
            act = por_id.get(lid)
            if act is None:
                continue
            nueva = _aplicar_revision(act, item, texto_doc)
            if nueva is not None:
                corregidas[lid] = nueva

    if not corregidas:
        return actuaciones
    return [corregidas.get(int(a.id_local), a) if a.id_local is not None else a for a in actuaciones]


def _aplicar_revision(
    act: ActuacionGeneradaDTO,
    item: dict[str, Any],
    texto_doc: str = "",
) -> ActuacionGeneradaDTO | None:
    trace = dict(act.trace or {})
    verbo = str(trace.get("verbo") or "")
    tipo = str(trace.get("tipo_documento") or "")
    prefijo = _catalogo_fijo(act.texto_final or "", verbo, tipo)
    if not prefijo or not verbo:
        return None

    cd = str(trace.get("cd") or "")
    ci = act.complemento_indirecto_text or ""
    cd_nuevo = item.get("cd_abierto")
    ci_nuevo = item.get("ci")
    cambio = False

    if act.id_complemento_directo is None and isinstance(cd_nuevo, str) and cd_nuevo.strip():
        candidato = recortar_en_limite(cd_nuevo, 700)
        if candidato and candidato != cd and _correccion_abierta(candidato, cd or act.texto_final or "", texto_doc):
            cd = candidato
            cambio = True
    if isinstance(ci_nuevo, str):
        candidato_ci = recortar_en_limite(ci_nuevo, 700)
        if candidato_ci != ci and (
            not candidato_ci
            or _correccion_abierta(candidato_ci, ci or act.texto_final or "", texto_doc)
        ):
            ci = candidato_ci
            cambio = True
    if not cambio:
        return None

    conector = ""
    m_con = re.search(
        r"\s(POR CONCEPTO DE|PORQUE|Con|De|A|CON)\s",
        act.texto_final or "",
        re.I,
    )
    if ci and m_con:
        conector = m_con.group(1)
    sujeto = (act.texto_final or "").split(" MEDIANTE ", 1)[0].strip()
    frase = construir_frase_completa(sujeto, tipo, verbo, cd, conector, ci)
    # La revisión no puede alterar el encabezado gramatical.
    if not frase.upper().startswith(prefijo.upper()):
        return None
    act.complemento_indirecto_text = ci
    act.texto_final = frase
    trace["cd"] = cd
    trace["revision_ia"] = True
    act.trace = trace
    return act


def _continua_texto(candidato: str, previo: str) -> bool:
    """Acepta la corrección si conserva el arranque del texto abierto original."""
    cand = re.sub(r"\W+", " ", (candidato or "").lower()).strip()
    prev = re.sub(r"\W+", " ", (previo or "").lower()).strip()
    if not cand or not prev:
        return False
    cabeza = prev[:36].strip()
    return bool(cabeza) and (cabeza in cand or cand[:36] in prev)


def _correccion_abierta(candidato: str, previo: str, texto_doc: str) -> bool:
    """La IA puede completar un corte o reemplazar un CI que solo repetía el CD."""
    if _continua_texto(candidato, previo):
        return True
    cand = re.sub(r"\W+", " ", (candidato or "").lower()).split()
    doc = re.sub(r"\W+", " ", (texto_doc or "").lower())
    utiles = [w for w in cand if len(w) > 3]
    if len(utiles) < 2 or not doc:
        return False
    hits = sum(1 for w in utiles if w in doc)
    return hits >= max(2, int(len(utiles) * 0.7))
