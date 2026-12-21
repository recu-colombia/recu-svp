"""Revisión final: una sola consulta IA con todas las actuaciones del proceso."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.clasificador.grammar_helpers import construir_frase_completa, recortar_en_limite
from app.clasificador.llm_cliente import completar_json
from app.interfaces.http.v2.schemas import ActuacionGeneradaDTO

logger = logging.getLogger(__name__)

_SYSTEM = (
    "Eres el revisor final de frases judiciales obtenidas de documentos de procesos judiciales colombianos. "
    "Recibes el contexto, la frase, el inciso y el fragmento completo del que salió cada actuación. "
    "Respondes una sola vez, solo con JSON."
)

_INSTRUCCIONES = """
Qué recibes:
1. Documentos del proceso: el texto completo de cada archivo, identificado por el nombre del archivo.
2. Actuaciones: la lista de frases ya armadas. Cada actuación trae:
   - id_local: número de esa frase en este análisis. No es el id de la base de datos. Devuélvelo igual para corregir la misma frase.
   - documento: archivo del que salió la frase.
   - inciso: numeral o aparte del documento, por ejemplo PRIMERO o 1. Puede venir vacío.
   - contexto: el texto alrededor del inciso, para ver qué se pidió o qué se decretó antes y después.
   - fragmento: el texto completo del que se obtuvo la oración. Si la frase quedó cortada, aquí está el texto entero.
   - frase_actual: la frase armada, con la forma SUJETO MEDIANTE TIPO_DOCUMENTO VERBO COMPLEMENTO_DIRECTO CONECTOR COMPLEMENTO_INDIRECTO.
   - tipo_documento y verbo: no los cambies.
   - complemento_directo: lo que la frase dice justo después del verbo. Es el objeto del acto.
   - complemento_directo_de_catalogo: si es true, ese complemento salió del catálogo SVP. No repitas esas mismas palabras en el complemento indirecto.
   - conector: palabra de enlace, por ejemplo POR CONCEPTO DE, PORQUE o A. Puede venir vacío. No lo incluyas dentro de los complementos.
   - complemento_indirecto: el texto que completa la frase después del complemento directo o del conector. Puede venir vacío. Este es el complemento que el sistema guarda.

Qué debes devolver:
Un solo JSON con esta forma:
{"actuaciones":[{"id_local":1,"complemento_directo":"texto","complemento_indirecto":"texto"}]}

Reglas de la respuesta:
- Incluye todas las actuaciones recibidas, cada una con el mismo id_local.
- complemento_directo y complemento_indirecto son el texto que debe quedar guardado y con el que se rearma la frase.
- Si un complemento ya está bien y completo, devuélvelo igual.
- Si el complemento indirecto sobra o repite el complemento directo, devuelve complemento_indirecto como texto vacío "".
- No devuelvas la frase completa. El sistema la vuelve a armar y guarda los complementos.
- No agregues sujeto, verbo, conector, ids, regla ni antecedente.
- Completa cualquier corte con el fragmento y el contexto. No dejes una palabra partida, como «de tod».

Cómo corregir:
- PRETENDE o SOLICITA pide un objeto. «El valor de la obligación contenida en el pagaré No. 128364…» queda «el pago del pagaré No. 128364 por $489.693». «Se condene al pago de costas y agencias en derecho» queda «la condena en costas y agencias en derecho».
- En una solicitud de medidas, el complemento directo es el pedido completo del fragmento: embargo, retención, bienes, cuentas y entidades. Quita el encabezado «medidas cautelares:» y el «Se decrete».
- Si el verbo ya expresa el acto, el complemento no repite el infinitivo. «PRETENDE RECONOZCA PERSONERÍA Me sea reconocido poder…» queda complemento directo «el reconocimiento de personería» y complemento indirecto «para actuar como apoderado judicial de la parte ejecutante». «RECONOCE RECONOZCA PERSONERÍA a para actuar al Dr. NOMBRE…» queda complemento directo «personería» y complemento indirecto «al Dr. NOMBRE, con T.P. …, en los términos conferidos».
- Si el complemento indirecto repite el directo, por ejemplo «PAGO DE LA OBLIGACIÓN» dos veces, devuelve complemento_indirecto "".
- En DECRETA MEDIDA CAUTELAR, el complemento directo se queda «MEDIDA CAUTELAR». El complemento indirecto no vuelve a decir «medida cautelar». Si el inciso solo decreta la medida pedida, complemento_indirecto es «solicitada». La frase queda «JUEZ MEDIANTE AUTO DECRETA MEDIDA CAUTELAR solicitada» y el sistema guarda «solicitada». Si el mismo inciso decreta el embargo concreto, guarda ese embargo, sin repetir «medida cautelar».
- En NIEGA, el complemento indirecto es el motivo. No repitas el encabezado «MEDIDAS CAUTELARES».
- En LIBRA MANDAMIENTO DE PAGO POR CONCEPTO DE, el complemento indirecto identifica el título, el concepto y el valor.
- Quita muletillas que no son complemento: «dispone:», «a para actuar».
- Conserva pagarés, facturas, montos, nombres, cédulas, tarjetas profesionales y entidades que estén en el fragmento o en el documento.
- No inventes datos. No unas dos actuaciones en una. No cambies el sentido del acto.
""".strip()


def revisar_actuaciones_con_ia(
    actuaciones: list[ActuacionGeneradaDTO],
    textos_por_documento: dict[str, str],
) -> list[ActuacionGeneradaDTO]:
    if not actuaciones:
        return actuaciones

    documentos = {
        nombre: (texto or "").strip()
        for nombre, texto in textos_por_documento.items()
        if (texto or "").strip()
    }
    if not documentos:
        return actuaciones

    payload = []
    for act in actuaciones:
        if act.id_local is None:
            continue
        trace = act.trace or {}
        documento = str(trace.get("documento") or "")
        texto_doc = documentos.get(documento) or ""
        fragmento = _fragmento_completo(str(trace.get("fragmento") or ""), texto_doc)
        payload.append(
            {
                "id_local": act.id_local,
                "documento": documento,
                "inciso": trace.get("inciso") or "",
                "contexto": _contexto(texto_doc, fragmento),
                "fragmento": fragmento,
                "frase_actual": act.texto_final,
                "verbo": trace.get("verbo"),
                "tipo_documento": trace.get("tipo_documento"),
                "complemento_directo": trace.get("cd"),
                "complemento_directo_de_catalogo": act.id_complemento_directo is not None,
                "conector": trace.get("conector") or "",
                "complemento_indirecto": act.complemento_indirecto_text or "",
            }
        )
    if not payload:
        return actuaciones

    prompt = (
        "Documentos del proceso:\n"
        f"{json.dumps(documentos, ensure_ascii=False)}\n\n"
        "Actuaciones:\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        f"{_INSTRUCCIONES}"
    )
    try:
        data = completar_json(_SYSTEM, prompt)
    except Exception:
        logger.exception("Revisión IA de frases falló actuaciones=%s", len(payload))
        return actuaciones

    items = data.get("actuaciones") if isinstance(data, dict) else None
    if not isinstance(items, list):
        logger.warning("Revisión IA sin lista de actuaciones")
        return actuaciones

    fuente = "\n".join(documentos.values())
    por_id = {int(a.id_local): a for a in actuaciones if a.id_local is not None}
    corregidas: dict[int, ActuacionGeneradaDTO] = {}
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
        doc = str((act.trace or {}).get("documento") or "")
        texto_doc = documentos.get(doc) or fuente
        nueva = _aplicar_revision(act, item, texto_doc)
        if nueva is not None:
            corregidas[lid] = nueva

    if not corregidas:
        return actuaciones
    logger.info("Revisión IA corrigió %s de %s actuaciones", len(corregidas), len(payload))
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
    fragmento = _fragmento_completo(str(trace.get("fragmento") or ""), texto_doc)
    fuente = " ".join(x for x in (texto_doc, fragmento, cd, ci, act.texto_final or "") if x)
    cd_nuevo = item.get("complemento_directo")
    ci_nuevo = item.get("complemento_indirecto")
    cambio = False

    if isinstance(cd_nuevo, str) and cd_nuevo.strip():
        candidato = recortar_en_limite(cd_nuevo, 2000)
        if candidato and candidato != cd and _correccion_fundada(candidato, fuente):
            cd = candidato
            cambio = True
    if isinstance(ci_nuevo, str):
        candidato_ci = recortar_en_limite(ci_nuevo, 2000)
        if candidato_ci != ci and (not candidato_ci or _correccion_fundada(candidato_ci, fuente)):
            ci = candidato_ci
            cambio = True
    if not cambio:
        return None

    conector = str(trace.get("conector") or "").strip()
    if not conector:
        m_con = re.search(
            r"\s(POR CONCEPTO DE|PORQUE|Con|De|A|CON)\s",
            act.texto_final or "",
            re.I,
        )
        if ci and m_con:
            conector = m_con.group(1)
    if not ci:
        conector = ""
    sujeto = (act.texto_final or "").split(" MEDIANTE ", 1)[0].strip()
    frase = construir_frase_completa(sujeto, tipo, verbo, cd, conector, ci)
    if not frase.upper().startswith(prefijo.upper()):
        return None
    act.complemento_indirecto_text = ci
    act.texto_final = frase
    trace["cd"] = cd
    trace["revision_ia"] = True
    act.trace = trace
    return act


def _catalogo_fijo(texto_final: str, verbo: str, tipo: str) -> str:
    cabeza = f"MEDIANTE {tipo} {verbo}".upper()
    up = (texto_final or "").upper()
    i = up.find(cabeza)
    if i == -1:
        return ""
    return (texto_final or "")[: i + len(cabeza)].strip()


def _colapsar(texto: str) -> str:
    return re.sub(r"\s+", " ", texto or "").strip()


def _indice(documento: str, fragmento: str) -> int:
    doc = documento.lower()
    frag = fragmento.lower()
    if not doc or not frag:
        return -1
    for n in (len(frag), 80, 48, 24):
        if len(frag) >= n:
            i = doc.find(frag[:n])
            if i >= 0:
                return i
    return -1


def _fragmento_completo(fragmento: str, documento: str) -> str:
    """Si el fragmento quedó cortado, recupera la oración completa desde el documento."""
    frag = _colapsar(fragmento)
    doc = _colapsar(documento)
    if not doc:
        return frag
    if not frag:
        return recortar_en_limite(doc, 2500)
    inicio = _indice(doc, frag)
    if inicio < 0:
        return frag
    tramo = doc[inicio:]
    fin = min(len(tramo), len(frag))
    if fin < len(tramo) and frag[-1:].isalnum() and tramo[fin : fin + 1].isalnum():
        while fin < len(tramo) and (tramo[fin].isalnum() or tramo[fin] in "áéíóúñÁÉÍÓÚÑ"):
            fin += 1
    if not frag.endswith((".", ";")):
        m = re.search(r"[.;](?:\s|$)", tramo[fin:])
        if m:
            fin = fin + m.end()
    return recortar_en_limite(tramo[:fin].strip(), 2500)


def _contexto(documento: str, fragmento: str) -> str:
    doc = _colapsar(documento)
    frag = _colapsar(fragmento)
    if not doc:
        return frag
    inicio = _indice(doc, frag) if frag else 0
    if inicio < 0:
        return recortar_en_limite(doc, 2000)
    desde = max(0, inicio - 500)
    hasta = min(len(doc), inicio + max(len(frag), 1) + 500)
    return doc[desde:hasta].strip()


def _correccion_fundada(candidato: str, fuente: str) -> bool:
    """Acepta la reescritura si los datos del candidato están en el documento o en la frase."""
    cand = re.sub(r"\W+", " ", (candidato or "").lower()).strip()
    base = re.sub(r"\W+", " ", (fuente or "").lower())
    if not cand or not base:
        return False
    for numero in re.findall(r"\d+", cand):
        if numero not in base:
            return False
    utiles = [w for w in cand.split() if len(w) > 3]
    if not utiles:
        return cand in base
    raices = {w[:5] if len(w) >= 5 else w for w in base.split()}
    hits = sum(1 for w in utiles if (w[:5] if len(w) >= 5 else w) in raices or w in base)
    return hits >= max(1, int(len(utiles) * 0.6))
