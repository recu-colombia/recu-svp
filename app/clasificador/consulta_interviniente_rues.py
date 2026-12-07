"""Consulta RUES vía recu-api y propone alta de interviniente (sin insertar).

No reimplementa SODA: usa POST /patrimonio/rues/consultar de recu-api.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from app.infrastructure.http.recu_api_rues_client import consultar_rues_por_documento

DOC_CC = 1
DOC_NIT = 4


def _strip(value: object | None) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _digitos(valor: str) -> str:
    return re.sub(r"\D+", "", valor or "")


def _nit_sin_dv(valor: str) -> Optional[str]:
    digits = _digitos(valor)
    if not digits:
        return None
    if len(digits) == 10:
        return digits[:9]
    return digits


def _es_juridica_rues(registro: dict) -> bool:
    clase = _strip(registro.get("clase_identificacion")).upper()
    if "NIT" in clase:
        return True
    if _strip(registro.get("razon_social")) and not _strip(registro.get("primer_apellido")):
        return True
    return bool(
        _strip(registro.get("organizacion_juridica")) or _strip(registro.get("tipo_sociedad"))
    )


def _limpiar_razon_social(nombre: str) -> str:
    nom = re.split(
        r"\s*(?:,?\s*(?:ADEM[AÁ]S|TAMBI[EÉ]N)\s+PODR[AÁ])\b",
        nombre or "",
        maxsplit=1,
        flags=re.I,
    )[0]
    return re.sub(r"\s+", " ", nom).strip(" .,")


def elegir_registro_rues(registros: list[dict]) -> Optional[dict]:
    if not registros:
        return None

    def _fecha_clave(registro: dict) -> str:
        for key in ("fecha_renovacion", "fecha_matricula", "fecha_actualizacion"):
            valor = _strip(registro.get(key))
            if valor:
                return valor
        return ""

    def clave(registro: dict) -> tuple:
        estado = _strip(registro.get("estado_matricula")).upper()
        activa = 1 if "ACTIV" in estado else 0
        return (activa, _fecha_clave(registro))

    return max(registros, key=clave)


def mapear_rues_a_interviniente(
    registro: dict,
    *,
    correo: str | None = None,
    detalle_rues: dict | None = None,
) -> dict[str, Any]:
    juridica = _es_juridica_rues(registro)
    nit = _nit_sin_dv(_strip(registro.get("nit")) or _strip(registro.get("numero_identificacion")))
    cc = _digitos(_strip(registro.get("numero_identificacion")))

    if juridica:
        nombre = _limpiar_razon_social(
            _strip(registro.get("razon_social")) or _strip(registro.get("sigla"))
        )
        bits = nombre.split()
        return {
            "nombre_completo": nombre,
            "tipo_persona": "Juridica",
            "genero": "Otro",
            "primer_nombre": bits[0] if bits else None,
            "segundo_nombre": " ".join(bits[1:]) if len(bits) > 1 else None,
            "primer_apellido": None,
            "segundo_apellido": None,
            "id_tipo_documento": DOC_NIT if nit else None,
            "numero_documento": nit,
            "correo": correo,
            "detalle_rues": detalle_rues,
        }

    partes = [
        _strip(registro.get("primer_nombre")),
        _strip(registro.get("segundo_nombre")),
        _strip(registro.get("primer_apellido")),
        _strip(registro.get("segundo_apellido")),
    ]
    nombre = " ".join(p for p in partes if p) or _strip(registro.get("razon_social"))
    return {
        "nombre_completo": nombre,
        "tipo_persona": "Natural",
        "genero": "Otro",
        "primer_nombre": partes[0] or None,
        "segundo_nombre": partes[1] or None,
        "primer_apellido": partes[2] or None,
        "segundo_apellido": partes[3] or None,
        "id_tipo_documento": DOC_CC if cc else None,
        "numero_documento": cc or None,
        "correo": correo,
        "detalle_rues": detalle_rues,
    }


def _campos_desde_candidato(candidato: Any) -> dict[str, Any]:
    nombre = (getattr(candidato, "nombre_completo", None) or "").strip()
    bits = nombre.split()
    return {
        "nombre_completo": nombre,
        "tipo_persona": getattr(candidato, "tipo_persona", None) or "Juridica",
        "genero": getattr(candidato, "genero", None) or "Otro",
        "primer_nombre": getattr(candidato, "primer_nombre", None) or (bits[0] if bits else None),
        "segundo_nombre": getattr(candidato, "segundo_nombre", None)
        or (" ".join(bits[1:]) if len(bits) > 1 else None),
        "primer_apellido": getattr(candidato, "primer_apellido", None),
        "segundo_apellido": getattr(candidato, "segundo_apellido", None),
        "id_tipo_documento": getattr(candidato, "id_tipo_documento", None),
        "numero_documento": getattr(candidato, "numero_documento", None) or None,
        "correo": getattr(candidato, "correo", None),
        "detalle_rues": None,
    }


def proponer_interviniente_desde_rues(
    candidato: Any,
    *,
    authorization: str | None = None,
    consultar_si_sin_documento: bool = False,
) -> dict[str, Any]:
    """
    Consulta RUES (solo si hay número de documento) y propone alta.

    No escribe en BD. Pensado para sandbox / preview.
    """
    nombre = (getattr(candidato, "nombre_completo", None) or "").strip()
    doc = _digitos(getattr(candidato, "numero_documento", None) or "") or (
        getattr(candidato, "numero_documento", None) or ""
    ).strip()

    out: dict[str, Any] = {
        "consulta_rues": False,
        "consulta_rues_omitida_motivo": None,
        "rues_success": False,
        "rues_error": None,
        "rues_via": None,
        "rues_total": 0,
        "rues_elegido": None,
        "sugerir_crear_interviniente": False,
        "crear_interviniente_ejecutado": False,
        "fuente_propuesta": None,
        "interviniente_propuesto": None,
        "interviniente_ya_en_bd": False,
    }

    if not nombre and not doc:
        out["consulta_rues_omitida_motivo"] = "sin_nombre_ni_documento"
        return out

    if not doc:
        # recu-api solo consulta por documento; no hay búsqueda por razón social.
        out["consulta_rues_omitida_motivo"] = "sin_numero_documento"
        if nombre and consultar_si_sin_documento:
            out["sugerir_crear_interviniente"] = True
            out["fuente_propuesta"] = "extracto"
            out["interviniente_propuesto"] = _campos_desde_candidato(candidato)
        elif nombre:
            out["sugerir_crear_interviniente"] = True
            out["fuente_propuesta"] = "extracto_sin_rues"
            out["interviniente_propuesto"] = _campos_desde_candidato(candidato)
        return out

    # Probar documento tal cual y variantes NIT/CC (9/10 dígitos) si la primera no da registros.
    intentos: list[str] = []
    for cand_doc in (doc, doc[:9] if len(doc) >= 9 else "", doc[:10] if len(doc) >= 10 else ""):
        c = (cand_doc or "").strip()
        if c and c not in intentos:
            intentos.append(c)

    out["consulta_rues"] = True
    out["rues_intentos_documento"] = intentos
    registros: list[dict] = []
    data: dict | None = None
    ultimo_error = None
    doc_efectivo = doc
    for cand_doc in intentos:
        resp = consultar_rues_por_documento(cand_doc, authorization=authorization)
        out["rues_success"] = bool(resp.get("success"))
        if not resp.get("success"):
            ultimo_error = resp.get("error")
            continue
        data = resp.get("data") if isinstance(resp.get("data"), dict) else None
        regs = list((data or {}).get("registros") or [])
        if regs:
            registros = regs
            doc_efectivo = cand_doc
            ultimo_error = None
            break
        ultimo_error = None

    out["rues_error"] = ultimo_error
    out["rues_total"] = int((data or {}).get("total") or len(registros)) if data else len(registros)
    out["rues_via"] = "documento"
    out["rues_documento_consultado"] = doc_efectivo

    elegido = elegir_registro_rues(registros)
    if elegido:
        out["rues_elegido"] = {
            "razon_social": _strip(elegido.get("razon_social")),
            "nit": _strip(elegido.get("nit")) or _strip(elegido.get("numero_identificacion")),
            "matricula": _strip(elegido.get("matricula")),
            "estado_matricula": _strip(elegido.get("estado_matricula")),
            "camara_comercio": _strip(elegido.get("camara_comercio")),
        }
        propuesto = mapear_rues_a_interviniente(
            elegido,
            correo=getattr(candidato, "correo", None),
            detalle_rues=(data or {}).get("detalle"),
        )
        out["interviniente_propuesto"] = propuesto
        out["sugerir_crear_interviniente"] = True
        out["fuente_propuesta"] = "rues_documento"
        return out

    # Sin hit RUES: aún se puede proponer desde el extracto del documento.
    if nombre:
        out["sugerir_crear_interviniente"] = True
        out["fuente_propuesta"] = "extracto_sin_hit_rues"
        out["interviniente_propuesto"] = _campos_desde_candidato(candidato)
    else:
        out["consulta_rues_omitida_motivo"] = None
        out["sugerir_crear_interviniente"] = False
        out["fuente_propuesta"] = None
    return out
