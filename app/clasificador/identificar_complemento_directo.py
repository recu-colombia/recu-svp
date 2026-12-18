"""Paso: complemento directo de la frase SVP, después del verbo.

Catálogo: svp.relacion_verbo_complemento_directo → tipos_complementos_directos.
Texto abierto: relacion_documento_verbo.verbo_texto_abierto o
relacion_verbo_complemento_directo.complemento_directo_texto_abierto.

Varios CD distintos en la misma ventana → varias frases (mismo verbo).
El infinitivo de ORDENA («notificar a la parte») se normaliza al CD NOTIFICAR;
el resto del complemento queda para el encadenamiento.

No concatena ciclos.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from app.clasificador.identificar_documento import (
    ANEXO,
    AUTO,
    CONSTANCIA,
    DEMANDA,
    MEMORIAL,
    OFICIO,
    REFORMA,
    SENTENCIA,
    TIPOS_ID,
    cuerpo_sobre_outlook,
    identificar_documento,
)
from app.clasificador.grammar_helpers import recortar_en_limite
from app.clasificador.identificar_verbos import (
    FUENTE_LLM,
    FUENTE_REGEX,
    _buscar_md,
    _desdoblar,
    _es_aporta_soporte,
    _es_impulso_procesal,
    _es_sustitucion_poder,
    _texto_ilegible,
    _partir_numerales,
    _parece_ocr_doble,
    _plano,
    _texto_doc,
    _ventana,
    _remite_link_expediente,
    _forma_terminacion,
    _verbo_de_numeral,
    catalogo_tipo,
    identificar_verbos,
)
from app.clasificador.svp_comun import close_engine, ollama_cfg as _ollama_cfg, take_engine

FUENTE_ABIERTO = "abierto"

_ALIAS: dict[str, tuple[str, ...]] = {
    "notificar": ("notificar", "notifiquese", "se notifique"),
    "mandamiento de pago": ("mandamiento de pago", "mandamiento ejecutivo"),
    "medida cautelar": (
        "medidas cautelares",
        "medida cautelar",
        "embargo y retencion",
        "cautelas",
        "embargo",
    ),
    "practica medida cautelar": (
        "practica medida cautelar",
        "practique el embargo",
        "decretar el embargo",
        "decreto el embargo",
        "embargo y retencion",
        "practique y",
        "practica de la medida",
    ),
    "so pena de desistimiento tacito": (
        "so pena de desistimiento tacito",
        "desistimiento tacito",
        "previo desistimiento tacito",
        "so pena de dar aplicacion al desistimiento",
        "articulo 317",
        "art 317",
        "termino de treinta (30) dias",
        "treinta (30) dias",
        "notificacion electronica",
        "certificado de notificacion",
    ),
    "seguir adelante con la ejecucion": (
        "seguir adelante con la ejecucion",
        "seguir adelante",
        "siga adelante",
    ),
    "proceso por desistimiento tacito": (
        "proceso por desistimiento tacito",
        "terminado el proceso",
        "por desistimiento tacito",
    ),
    "pago de la obligacion": (
        "pago de la obligacion",
        "pago total de la obligacion",
        "por pago total",
    ),
    "retiro de la demanda": ("retiro de la demanda", "retirada la demanda"),
    "desistimiento de las pretensiones": (
        "desistimiento de las pretensiones",
        "desistir de las pretensiones",
    ),
    "transaccion": ("transaccion",),
    "conciliacion": ("conciliacion",),
    "archivo del expediente": (
        "archivo del expediente",
        "archivar el expediente",
        "archivo definitivo",
    ),
    "pretension": ("pretensiones de la demanda", "las pretensiones", "pretensiones"),
    "pago de costas": ("pago de costas", "condena en costas", "condenar en costas"),
    "liquidacion de condena": ("liquidacion de condena", "liquidacion de costas"),
    "condena": ("liquidacion de costas", "condena"),
    "orden": (
        "se realizo la notificacion",
        "notificacion electronica",
        "certificado de notificacion",
        "soporte notificacion",
        "la orden",
        "cumplir la orden",
    ),
    "notificacion": ("notificacion",),
    "oficio": ("oficio",),
    "traslado": ("traslado",),
    "demanda": ("demanda", "el presente proceso", "proceso ejecutivo", "presente proceso"),
    "personería": (
        "personeria adjetiva",
        "reconocer personeria",
        "reconozca personeria",
        "reconozcase personeria",
        "personeria para actuar",
    ),
}


@dataclass(frozen=True)
class ComplementoCatalogo:
    id: int
    nombre: str
    texto_abierto: bool = False


@dataclass
class IdentificacionCD:
    complemento: Optional[str]
    complemento_id: Optional[int]
    texto_libre: bool
    fuente: str
    fragmento: str
    numeral: str = ""
    verbo: str = ""
    verbo_id: Optional[int] = None

    def to_dict(self) -> dict:
        return asdict(self)


def catalogo_cd(verbo_id: int, engine: Any = None) -> list[ComplementoCatalogo]:
    eng, propio = take_engine(engine)
    try:
        filas = eng.get_complementos_directos_by_verbo(verbo_id) or []
    finally:
        close_engine(eng, propio)
    out: list[ComplementoCatalogo] = []
    vistos: set[int] = set()
    for fila in filas:
        cid = int(fila["id"])
        if cid in vistos:
            continue
        vistos.add(cid)
        out.append(
            ComplementoCatalogo(
                cid,
                (fila.get("nombre") or "").strip().upper(),
                bool(fila.get("permite_texto_abierto_directo")),
            )
        )
    return out


def permite_texto_abierto(
    verbo_id: int,
    tipo_documento_id: Optional[int],
    engine: Any = None,
) -> bool:
    """Solo verbo_texto_abierto del par documento+verbo (no el flag de un CD aislado)."""
    if tipo_documento_id is None:
        return False
    eng, propio = take_engine(engine)
    try:
        eng.cursor.execute(
            """
            SELECT 1 FROM svp.relacion_documento_verbo
            WHERE id_tipo_verbo = %s AND id_tipo_documento = %s
              AND verbo_texto_abierto = true
            LIMIT 1
            """,
            (verbo_id, tipo_documento_id),
        )
        return eng.cursor.fetchone() is not None
    except Exception:
        return False
    finally:
        close_engine(eng, propio)


def resolver_verbo_id(
    verbo: str,
    tipo_documento: str,
    engine: Any = None,
) -> Optional[int]:
    nombre = (verbo or "").strip().upper()
    if not nombre:
        return None
    for v in catalogo_tipo(tipo_documento, engine):
        if v.nombre == nombre:
            return v.id
    eng, propio = take_engine(engine)
    try:
        eng.cursor.execute(
            "SELECT id FROM svp.tipos_verbos WHERE upper(nombre) = %s LIMIT 1",
            (nombre,),
        )
        row = eng.cursor.fetchone()
        return int(row["id"]) if row else None
    except Exception:
        return None
    finally:
        close_engine(eng, propio)


def cuerpo_pretensiones(texto: str, max_chars: int = 16000) -> str:
    t = texto or ""
    upper = t.upper()
    inicio = -1
    for marca in ("I. PRETENSIONES", "I.PRETENSIONES", "PRETENSIONES", "PRETENDE"):
        i = upper.find(marca)
        if i != -1 and (inicio == -1 or i < inicio):
            inicio = i
    if inicio == -1:
        return t[:max_chars]
    fin = len(t)
    for marca in (
        "II. HECHOS",
        "II.HECHOS",
        "II. HECHOS",
        "\nII.",
        "\nHECHOS\n",
        "\nHECHOS.",
        "\nHECHOS ",
        "FUNDAMENTOS",
        "MEDIDAS CAUTELARES",
        "PRUEBAS",
        "PROCESO, COMPETENCIA",
        "PROCESO COMPETENCIA",
        "PROCESO, COMPETENCI",
        "COMPETENCIA Y CUANTIA",
        "COMPETENCIA Y CUANTÍA",
    ):
        j = upper.find(marca, inicio + 12)
        if j != -1:
            fin = min(fin, j)
    return t[inicio:fin][:max_chars].strip()


def _es_encabezado_pretension(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    if len(p) < 12 or p in {"pretende"}:
        return True
    if re.search(r"^requerir al demandado para el pago", p) and "$" not in (cuerpo or ""):
        return True
    if p.startswith("sirvase") and "siguientes cantidades" in p and not re.search(
        r"la suma|el valor|\$", p[:180]
    ):
        return True
    return False


def _es_pretension_util(cuerpo: str) -> bool:
    if _es_encabezado_pretension(cuerpo):
        return False
    p = _plano(cuerpo)
    if re.search(r"me ha conferido poder|articulo 78 del cgp|naturaleza de la deuda", p):
        return False
    if re.search(r"reconoc.{0,40}(?:poder|personer)|personeria", p):
        return True
    if _texto_ilegible(cuerpo):
        return False
    return bool(
        re.search(
            r"la suma|el valor|por valor|interes|capital|costas|agencias|"
            r"librar mandamiento|libre mandamiento|factura|pagare|titulo valor|\$",
            p,
        )
    )


_ORDINALES_PRET = (
    r"PRIMERO|PRIMERA|SEGUNDO|SEGUNDA|TERCERO|TERCERA|CUARTO|CUARTA|"
    r"QUINTO|QUINTA|SEXTO|SEXTA|S[EÉ]PTIMO|S[EÉ]PTIMA|OCTAVO|OCTAVA|NOVENO|NOVENA|"
    r"DECIMO(?:TERCERO|CUARTO|QUINTO|SEXTO|S[EÉ]PTIMO|OCTAVO|NOVENO)|"
    r"UND[EÉ]CIMO|DUOD[EÉ]CIMO|"
    r"D[EÉ]CIMO(?:\s+(?:PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO))?"
)

_RE_ORDINAL_PEGADO = re.compile(
    # Solo tras dígito o cierre: no partir DUODÉCIMO ni UNDÉCIMO por dentro.
    r"(?<=[0-9.)])"
    r"(?=(?:" + _ORDINALES_PRET + r")\s*[.:\-–])",
    re.IGNORECASE,
)

_RE_ORDINAL_SEPARADO = re.compile(
    r"(?<=[\s.;:])(?=(?:" + _ORDINALES_PRET + r")\s*[.:\-–])",
    re.IGNORECASE,
)


def _limpiar_cuerpo_pretension(cuerpo: str) -> str:
    t = (cuerpo or "").strip()
    t = re.split(
        r"(?i)\s+(?:II|III|IV|V)\.\s*(?:HECHOS|FUNDAMENTOS|PRUEBAS|MEDIDAS)?\s*$",
        t,
        maxsplit=1,
    )[0]
    t = re.sub(r"(?i)\s+(?:II|III|IV)\.\s*$", "", t).strip(" \t.;")
    return t


def _partir_pretensiones(texto: str) -> list[tuple[str, str]]:
    texto_norm = _RE_ORDINAL_PEGADO.sub("\n", texto or "")
    texto_norm = _RE_ORDINAL_SEPARADO.sub("\n", texto_norm)
    partes = _partir_numerales(texto_norm)
    if not partes:
        cuerpo = (texto or "").strip()
        if cuerpo and _es_pretension_util(cuerpo):
            return [("", cuerpo)]
        return []
    # Subítems A) B) C) dentro de un PRIMERO, etc.
    out: list[tuple[str, str]] = []
    re_letra = re.compile(r"(?:^|\n)\s*([A-H])\)\s+", re.IGNORECASE)
    for et, cuerpo in partes:
        letras = list(re_letra.finditer(cuerpo))
        if len(letras) >= 2:
            for i, m in enumerate(letras):
                fin = letras[i + 1].start() if i + 1 < len(letras) else len(cuerpo)
                item = cuerpo[m.end() : fin].strip()
                if item:
                    out.append((f"{et}-{m.group(1).upper()}", item))
        elif cuerpo.strip():
            inner = list(
                re.finditer(
                    r"(?:^|\n)\s*(\d{1,2})\s*[.)\-–]+\s+(?=(?:la suma|el valor|por |se ))",
                    cuerpo,
                    re.IGNORECASE,
                )
            )
            if len(inner) >= 2:
                for i, m in enumerate(inner):
                    fin = inner[i + 1].start() if i + 1 < len(inner) else len(cuerpo)
                    item = cuerpo[m.end() : fin].strip()
                    if item:
                        out.append((f"{et}-{m.group(1)}", item))
            else:
                out.append((et, cuerpo.strip()))
    vistos: list[str] = []
    limpios: list[tuple[str, str]] = []
    for et, c in out:
        c = _limpiar_cuerpo_pretension(c)
        if not c or not _es_pretension_util(c):
            continue
        clave = _plano(c)[:160]
        if clave and clave in vistos:
            continue
        if clave:
            vistos.append(clave)
        limpios.append((et, c))
    return limpios


def _variantes_cd(nombre: str) -> list[str]:
    p = _plano(nombre)
    vars_ = {p}
    vars_.update(_ALIAS.get(p, ()))
    if p.startswith("recurso de "):
        vars_.add(p.replace("recurso de ", ""))
    return sorted(vars_, key=len, reverse=True)


def _buscar_cd_regex(
    texto: str,
    catalogo: Sequence[ComplementoCatalogo],
) -> list[IdentificacionCD]:
    if not texto or not catalogo:
        return []
    fuente = _desdoblar(texto) if _parece_ocr_doble(texto) else texto
    plano = _plano(fuente)
    crudos: list[tuple[int, int, ComplementoCatalogo, str]] = []
    for cd in sorted(catalogo, key=lambda c: len(c.nombre), reverse=True):
        for var in _variantes_cd(cd.nombre):
            if len(var) < 4:
                continue
            for m in re.finditer(rf"(?<![a-z0-9]){re.escape(var)}(?![a-z0-9])", plano):
                crudos.append((m.start(), m.end(), cd, m.group(0)))
    crudos.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    ocupados: list[tuple[int, int]] = []
    out: list[IdentificacionCD] = []
    vistos: set[int] = set()
    for ini, fin, cd, frag in crudos:
        if cd.id in vistos:
            continue
        if any(not (fin <= a or ini >= b) for a, b in ocupados):
            continue
        ocupados.append((ini, fin))
        vistos.add(cd.id)
        out.append(
            IdentificacionCD(
                cd.nombre,
                cd.id,
                False,
                FUENTE_REGEX,
                recortar_en_limite(texto[ini:] if ini < len(texto) else (texto or frag), 900),
            )
        )
    return out


def _llm_cd(
    verbo: str,
    texto: str,
    catalogo: Sequence[ComplementoCatalogo],
    *,
    model: Optional[str] = None,
    ollama_url: Optional[str] = None,
) -> list[IdentificacionCD]:
    if not texto.strip() or not catalogo:
        return []
    from app.clasificador.identificar_sujeto import _call_ollama_json

    if not model or not ollama_url:
        m, u = _ollama_cfg()
        model = model or m
        ollama_url = ollama_url or u
    lista = "\n".join(f"- {c.nombre} (id={c.id})" for c in catalogo)
    prompt = (
        "Elige uno o varios complementos directos SOLO de esta lista, para el verbo "
        f"{verbo}. No inventes nombres.\n"
        "Si el texto dice «notificar a la parte», el CD es NOTIFICAR.\n"
        f"Catálogo:\n{lista}\n\nTexto:\n{texto[:3500]}\n\n"
        'JSON: {"complementos": [{"nombre": "NOTIFICAR", "id": 11}]}'
    )
    try:
        data = _call_ollama_json(prompt, model=model, ollama_url=ollama_url)
    except Exception:
        return []
    filas = data.get("complementos") if isinstance(data, dict) else None
    if not isinstance(filas, list):
        uno = data.get("nombre") if isinstance(data, dict) else None
        filas = [{"nombre": uno, "id": data.get("id")}] if uno else []
    por_nombre = {c.nombre: c for c in catalogo}
    por_id = {c.id: c for c in catalogo}
    out: list[IdentificacionCD] = []
    vistos: set[int] = set()
    for fila in filas:
        if not isinstance(fila, dict):
            continue
        nombre = str(fila.get("nombre") or "").strip().upper()
        cat = por_nombre.get(nombre)
        if cat is None and fila.get("id") is not None:
            try:
                cat = por_id.get(int(fila["id"]))
            except (TypeError, ValueError):
                cat = None
        if cat is None or cat.id in vistos:
            continue
        vistos.add(cat.id)
        out.append(IdentificacionCD(cat.nombre, cat.id, False, FUENTE_LLM, recortar_en_limite(texto, 900)))
    return out


def _limpiar_texto_abierto(texto: str, *, es_auto: bool = False) -> str:
    """Limpia encabezados Outlook, membretes, prefijos de numeral crudos y pies de página."""
    t = _limpiar_encabezado_auto(texto) if es_auto else (texto or "").strip()
    if not t:
        return ""
    if re.search(r"(?i)^\s*outlook\b.{0,300}\b(?:desde|de|from)\s*:", t[:400], re.S):
        m_cuerpo = re.search(
            r"(?i)\b(?:respetado|cordial\s+saludo|buen(?:os|as)\s+d[ií]as|se[ñn]or(?:es|a)?\s+juez|"
            r"me\s+permito|nos\s+permitimos|por\s+medio\s+del\s+presente|asunto\s*:)\b",
            t,
        )
        if m_cuerpo:
            t = t[m_cuerpo.start() :]
    t = re.split(
        r"(?i)(?:consejo\s+seccional\s+de\s+la\s+judicatura|p[aá]gina\s+\d+\s+de\s+\d+|firmado\s+por\s*:)",
        t,
        maxsplit=1,
    )[0]
    t = re.sub(r"^\s*(?:\d{1,2}\s*[:.)\-–]\s*|:\s*)+", "", t)
    return re.sub(r"\s+", " ", t).strip()


def _limpiar_encabezado_auto(texto: str) -> str:
    """Elimina membrete/radicado/partes del inicio de un auto antes de armar CD abierto."""
    t = (texto or "").strip()
    if not t:
        return ""
    m_cuerpo = re.search(
        r"(?i)\b(?:resuelve|dispone|se\s+requiere|requi[eé]r(?:ese|ase)|requiere\s+a\s+la\s+parte|"
        r"ord[eé]n(?:ese|ase)|para\s+los\s+fines\s+pertinentes|se\s+incorpora)\b",
        t,
    )
    if m_cuerpo and m_cuerpo.start() > 0:
        cabeza = _plano(t[: m_cuerpo.start()])
        if any(k in cabeza for k in ("juzgado", "radicado", "demandante", "demandado", "rama judicial")):
            return t[m_cuerpo.start() :].strip()
    lineas = [ln.strip() for ln in t.splitlines() if ln.strip()]
    sin_cab: list[str] = []
    en_cabecera = True
    for ln in lineas:
        pl = _plano(ln)
        if en_cabecera and re.match(
            r"^(?:republica de colombia|rama judicial|juzgado\b|proceso\b|radicado\b|rad\.?\b|"
            r"demandante\b|demandado\b|ejecutante\b|ejecutado\b|asunto\b|referencia\b|auto\s+(?:interlocutorio|de\s+sustanciacion)\b)",
            pl,
        ):
            continue
        en_cabecera = False
        sin_cab.append(ln)
    return "\n".join(sin_cab).strip() or t


def _unidades_texto(
    tipo: str,
    texto: str,
    verbo_id: int,
    engine: Any,
) -> list[tuple[str, str]]:
    tipo_u = (tipo or "").strip().upper()
    if tipo_u in {DEMANDA, REFORMA}:
        return _partir_pretensiones(cuerpo_pretensiones(texto))
    ventana = _ventana(tipo_u, texto)
    if tipo_u in {AUTO, SENTENCIA, MEMORIAL}:
        partes = _partir_numerales(ventana)
        if partes:
            cat_v = catalogo_tipo(tipo_u, engine)
            propias: list[tuple[str, str]] = []
            for et, cuerpo in partes:
                hit = _verbo_de_numeral(cuerpo, cat_v)
                if hit and hit.verbo_id == verbo_id:
                    propias.append((et, cuerpo))
            if propias:
                return propias
        return [("", ventana)] if ventana.strip() else []
    return [("", ventana)] if (ventana or "").strip() else [("", (texto or "")[:8000])]


def identificar_complementos_directos(
    tipo_documento: str,
    verbo: str,
    texto: str,
    *,
    verbo_id: Optional[int] = None,
    nombre_pdf: str = "",
    usar_llm: bool = True,
    engine: Any = None,
    model: Optional[str] = None,
    ollama_url: Optional[str] = None,
) -> list[IdentificacionCD]:
    tipo = (tipo_documento or "").strip().upper()
    if not tipo and nombre_pdf:
        tipo = identificar_documento(nombre_pdf, texto or "").tipo
    if tipo == ANEXO or not tipo:
        return []
    verbo_u = (verbo or "").strip().upper()
    vid = verbo_id or resolver_verbo_id(verbo_u, tipo, engine)
    if vid is None:
        return []
    tipo_id = TIPOS_ID.get(tipo)
    catalogo = catalogo_cd(vid, engine)
    abierto = permite_texto_abierto(vid, tipo_id, engine)
    unidades = _unidades_texto(tipo, texto or "", vid, engine)

    if verbo_u == "NIEGA" and re.search(
        r"abstenerse de reconoc|niega.{0,30}personer", _plano(texto)
    ):
        pers = next((c for c in catalogo if "PERSONER" in (c.nombre or "")), None)
        if pers is not None:
            frag = re.sub(r"\s+", " ", (texto or "")[:400]).strip()
            return [
                IdentificacionCD(
                    pers.nombre,
                    pers.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
        return [
            IdentificacionCD(
                "PERSONERÍA",
                None,
                True,
                FUENTE_ABIERTO,
                (texto or "")[:240],
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "RECONOCE":
        pers = next((c for c in catalogo if "PERSONER" in (c.nombre or "")), None)
        if pers is not None:
            frag = re.sub(r"\s+", " ", (texto or "")[:400]).strip()
            return [
                IdentificacionCD(
                    pers.nombre,
                    pers.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    if verbo_u == "SUBSANA":
        dem = next((c for c in catalogo if (c.nombre or "") == "DEMANDA"), None)
        if dem is not None:
            frag = re.sub(r"\s+", " ", (texto or "")[:800]).strip() or "SUBSANA"
            return [
                IdentificacionCD(
                    dem.nombre,
                    dem.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    forma = _forma_terminacion(texto or "") if verbo_u in {"TERMINA", "SOLICITA"} else ""
    if verbo_u == "TERMINA" and forma:
        cat = next((c for c in catalogo if (c.nombre or "") == forma), None)
        frag = re.sub(r"\s+", " ", texto or "").strip() or forma
        return [
            IdentificacionCD(
                forma,
                cat.id if cat is not None else None,
                cat is None,
                FUENTE_REGEX if cat is not None else FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "ARCHIVA":
        cat = next(
            (c for c in catalogo if (c.nombre or "") == "ARCHIVO DEL EXPEDIENTE"),
            None,
        )
        frag = re.sub(r"\s+", " ", texto or "").strip() or "ARCHIVO DEL EXPEDIENTE"
        return [
            IdentificacionCD(
                "ARCHIVO DEL EXPEDIENTE",
                cat.id if cat is not None else None,
                cat is None,
                FUENTE_REGEX if cat is not None else FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "SOLICITA" and forma:
        p_sol = _plano(texto or "")[:1200]
        es_cumplimiento = bool(
            forma == "PROCESO POR DESISTIMIENTO TÁCITO"
            and re.search(
                r"cumpl(?:e|imiento)|aporta(?:r)?\s+notific|allega(?:r)?\s+(?:la\s+)?(?:copia|notific|constancia)|"
                r"en\s+atencion\s+al\s+auto|constancia\s+de\s+notific|requerimiento\s+previo",
                p_sol,
            )
            and not re.search(
                r"solicito\s+(?:se\s+)?(?:decrete|declare)\s+(?:la\s+)?terminacion|"
                r"terminacion\s+del\s+proceso\s+por\s+desistimiento",
                p_sol,
            )
        )
        if not es_cumplimiento:
            cat = next((c for c in catalogo if (c.nombre or "") == forma), None)
            frag = re.sub(r"\s+", " ", texto or "").strip() or forma
            return [
                IdentificacionCD(
                    forma,
                    cat.id if cat is not None else None,
                    cat is None,
                    FUENTE_REGEX if cat is not None else FUENTE_ABIERTO,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    if verbo_u == "SOLICITA" and re.search(
        r"solicitud de nulidad|solicito la nulidad", _plano(texto or "")[:800]
    ):
        frag = re.sub(r"\s+", " ", texto or "").strip() or "NULIDAD"
        return [
            IdentificacionCD(
                "NULIDAD",
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "SOLICITA" and re.search(r"levantamiento", _plano(texto or "")[:500]):
        frag = re.sub(r"\s+", " ", texto or "").strip() or "LEVANTAMIENTO DE MEDIDA CAUTELAR"
        return [
            IdentificacionCD(
                "LEVANTAMIENTO DE MEDIDA CAUTELAR",
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "SOLICITA" and _es_impulso_procesal(nombre_pdf, texto or ""):
        return [
            IdentificacionCD(
                "IMPULSO PROCESAL",
                None,
                True,
                FUENTE_ABIERTO,
                "IMPULSO PROCESAL",
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "SOLICITA" and _es_sustitucion_poder(nombre_pdf, texto or ""):
        return [
            IdentificacionCD(
                "SUSTITUCIÓN DE PODER",
                None,
                True,
                FUENTE_ABIERTO,
                "SUSTITUCIÓN DE PODER",
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "APORTA" and re.search(r"requerimiento", _plano((nombre_pdf or "") + " " + (texto or "")[:800])):
        frag = re.sub(r"\s+", " ", texto or "").strip()
        return [
            IdentificacionCD(
                "DOCUMENTO REQUERIDO",
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "APORTA" and _es_aporta_soporte(nombre_pdf, texto or ""):
        cuerpo = cuerpo_sobre_outlook(texto or "") or (texto or "")
        frag = re.sub(r"\s+", " ", cuerpo).strip()
        frag = re.sub(
            r"(?i)^(outlook|desde[^\n]+|fecha[^\n]+|para[^\n]+|cc[^\n]+)\s*",
            "",
            frag,
        ).strip()
        if re.search(r"retencion salarial|ultimo descuento", _plano(frag)):
            cd_txt = "SOPORTE DE RETENCIÓN SALARIAL"
        elif re.search(r"deposito judicial", _plano(frag)):
            cd_txt = "SOPORTE DE DEPÓSITO JUDICIAL"
        else:
            cd_txt = "SOPORTE"
        return [
            IdentificacionCD(
                cd_txt,
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "CUMPLE" and _remite_link_expediente(texto or ""):
        return [
            IdentificacionCD(
                "envío del enlace del expediente",
                None,
                True,
                FUENTE_ABIERTO,
                "envío del enlace del expediente",
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u in {"HACE", "CUMPLE"} and tipo == CONSTANCIA:
        frag = re.sub(r"\s+", " ", (texto or "")[:900]).strip()
        frag = re.sub(
            r"(?i)^.*?informe secretarial\s*",
            "",
            frag,
            count=1,
        ).strip()
        frag = re.split(
            r"(?i)\s*(?:s[ií]rvase proveer|paola andrea|firmado por|secretaria\s*$|"
            r"\bRESUELVE\b|\bDISPONE\b|REPÚBLICA DE COLOMBIA|REPUBLICA DE COLOMBIA)",
            frag,
            maxsplit=1,
        )[0].strip(" .,;")
        if re.search(r"constancia digital de publicacion|notificacion por estado", _plano(frag)):
            frag = "publicación por estado"
        m_rad = re.search(
            r"(?is)(?:me permito informarle.{0,80})?(la demanda.{0,160}radicad[oa].{0,80})",
            frag,
        )
        if m_rad:
            frag = re.sub(r"\s+", " ", m_rad.group(0)).strip()
        m_ent = re.search(
            r"(?is)notificaci[oó]n oficio(?:\s+civil)?\s*\d{2,5}",
            frag,
        )
        if m_ent:
            frag = re.sub(r"\s+", " ", m_ent.group(0)).strip()
        if len(frag) < 20:
            frag = (texto or "")[:240]
        return [
            IdentificacionCD(
                recortar_en_limite(frag, 900),
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]

    if verbo_u == "NIEGA":
        p = _plano(texto)
        pret = next((c for c in catalogo if "PRETENS" in (c.nombre or "").upper()), None)
        if pret is not None and re.search(
            r"pretend|pretension|orden de ejecucion|mandamiento", p
        ) and not re.search(r"medida cautelar", p[:240]):
            frag = re.sub(r"\s+", " ", (texto or "")).strip()
            return [
                IdentificacionCD(
                    pret.nombre,
                    pret.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    if verbo_u == "CONDENA" and re.search(
        r"(?i)\bconden\w*\s+en\s+costas\b",
        texto or "",
    ):
        frag = re.sub(r"\s+", " ", (texto or "")).strip()
        return [
            IdentificacionCD(
                "EN COSTAS",
                None,
                True,
                FUENTE_ABIERTO,
                recortar_en_limite(frag, 900),
                "",
                verbo_u,
                vid,
            )
        ]
    if verbo_u == "ORDENA" and tipo == AUTO:
        m_rem = re.search(
            r"(?is)((?:ordenar|ord[eé]nese|remitir|rem[ií]tase|remita)\b"
            r".{0,280}?(?:expediente|mensajes de datos|oficina judicial)"
            r"[^.]{0,180})",
            texto or "",
        )
        if m_rem:
            frag = re.sub(r"\s+", " ", m_rem.group(1)).strip(" -.,;")
            return [
                IdentificacionCD(
                    recortar_en_limite(frag, 900),
                    None,
                    True,
                    FUENTE_ABIERTO,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    if verbo_u == "ORDENA" and tipo == OFICIO:
        prac = next((c for c in catalogo if "PRACTICA MEDIDA" in (c.nombre or "")), None)
        if prac is not None:
            frag = re.sub(r"\s+", " ", (texto or "")).strip()
            return [
                IdentificacionCD(
                    prac.nombre,
                    prac.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]
    if verbo_u == "RESPONDE":
        ofi = next((c for c in catalogo if (c.nombre or "") == "OFICIO"), None)
        if ofi is not None:
            frag = re.sub(r"\s+", " ", (texto or "")).strip()
            return [
                IdentificacionCD(
                    ofi.nombre,
                    ofi.id,
                    False,
                    FUENTE_REGEX,
                    recortar_en_limite(frag, 900),
                    "",
                    verbo_u,
                    vid,
                )
            ]

    if verbo_u == "LIBRA":
        mand = next((c for c in catalogo if "MANDAMIENTO" in (c.nombre or "")), None)
        if mand is not None:
            out_l: list[IdentificacionCD] = []
            vistos_libra: set[str] = set()
            for et, cuerpo in unidades or [("", texto or "")]:
                frag = re.sub(r"\s+", " ", cuerpo).strip()
                if not frag:
                    continue
                p_frag = _plano(frag)
                # Evitar clasificar el aviso de términos de pago/excepciones (5 y 10 días) como LIBRA.
                if re.search(
                    r"(?:termino|plazo)\s+de\s+(?:cinco|5)\s*(?:\(\s*5\s*\))?\s*dias\s+para\s+pagar|"
                    r"(?:diez|10)\s*(?:\(\s*10\s*\))?\s*dias\s+para\s+(?:proponer\s+)?excepcion",
                    p_frag[:400],
                ) and not re.search(r"librar\s+mandamiento|\$\s*[\d.,]+", p_frag[:220]):
                    continue
                ids_l = tuple(sorted(re.findall(r"fe[-\s]?0*(\d{2,})", p_frag)))
                montos_l = tuple(sorted(re.findall(r"\$\s*[\d.'’]+", frag)))
                concepto_l = (
                    "intereses"
                    if re.search(r"interes", p_frag) and "capital" not in p_frag
                    else "capital"
                )
                clave_l = "|".join(
                    (
                        ",".join(ids_l),
                        ",".join(montos_l),
                        concepto_l,
                        p_frag[:80] if not ids_l and not montos_l else "",
                    )
                )
                if clave_l in vistos_libra:
                    continue
                vistos_libra.add(clave_l)
                out_l.append(
                    IdentificacionCD(
                        mand.nombre,
                        mand.id,
                        False,
                        FUENTE_REGEX,
                        recortar_en_limite(frag, 900),
                        et,
                        verbo_u,
                        vid,
                    )
                )
            if out_l:
                return out_l

    pers_cd = next((c for c in catalogo if "PERSONER" in (c.nombre or "")), None)
    if verbo_u in {"PRETENDE", "SOLICITA"}:
        out_pe: list[IdentificacionCD] = []
        for et, cuerpo in unidades or [("", texto or "")]:
            frag = re.sub(r"\s+", " ", cuerpo).strip()
            if not frag:
                continue
            if re.search(r"reconoc.{0,40}(?:poder|personer)|personeria", _plano(cuerpo)):
                if pers_cd is not None:
                    out_pe.append(
                        IdentificacionCD(
                            pers_cd.nombre,
                            pers_cd.id,
                            False,
                            FUENTE_REGEX,
                            recortar_en_limite(frag, 900),
                            et,
                            verbo_u,
                            vid,
                        )
                    )
                else:
                    out_pe.append(
                        IdentificacionCD(
                            "PERSONERÍA",
                            None,
                            True,
                            FUENTE_ABIERTO,
                            recortar_en_limite(frag, 900),
                            et,
                            verbo_u,
                            vid,
                        )
                    )
            else:
                frag = recortar_en_limite(_limpiar_cuerpo_pretension(frag), 700)
                if not frag:
                    continue
                out_pe.append(
                    IdentificacionCD(
                        frag,
                        None,
                        True,
                        FUENTE_ABIERTO,
                        recortar_en_limite(frag, 700),
                        et,
                        verbo_u,
                        vid,
                    )
                )
        if out_pe:
            return out_pe

    if abierto and not catalogo:
        out: list[IdentificacionCD] = []
        for et, cuerpo in unidades:
            frag = recortar_en_limite(_limpiar_texto_abierto(cuerpo, es_auto=(tipo == AUTO)), 700)
            if not frag:
                continue
            out.append(
                IdentificacionCD(
                    frag,
                    None,
                    True,
                    FUENTE_ABIERTO,
                    recortar_en_limite(frag, 700),
                    et,
                    verbo_u,
                    vid,
                )
            )
        return out

    out: list[IdentificacionCD] = []
    for et, cuerpo in unidades:
        hits = _buscar_cd_regex(cuerpo, catalogo)
        if hits:
            if verbo_u == "CUMPLE" and any(
                "desistimiento" in _plano(h.complemento or "") for h in hits
            ):
                hits = [
                    h
                    for h in hits
                    if _plano(h.complemento or "") != "orden"
                ]
            vistos_n: set[int] = set()
            for h in hits:
                if h.complemento_id in vistos_n:
                    continue
                vistos_n.add(h.complemento_id or -1)
                h.numeral = et
                h.verbo = verbo_u
                h.verbo_id = vid
                out.append(h)
            continue
        frag = recortar_en_limite(_limpiar_texto_abierto(cuerpo, es_auto=(tipo == AUTO)), 700)
        if frag and (abierto or not hits):
            out.append(
                IdentificacionCD(
                    frag,
                    None,
                    True,
                    FUENTE_ABIERTO,
                    recortar_en_limite(frag, 700),
                    et,
                    verbo_u,
                    vid,
                )
            )
    if out:
        return out

    if catalogo and usar_llm:
        ventana = "\n\n".join(c for _, c in unidades) or (texto or "")[:4000]
        llm = _llm_cd(verbo_u, ventana, catalogo, model=model, ollama_url=ollama_url)
        for h in llm:
            h.verbo = verbo_u
            h.verbo_id = vid
        if llm:
            return llm

    if abierto:
        for et, cuerpo in unidades:
            frag = re.sub(r"\s+", " ", cuerpo).strip()
            if not frag:
                continue
            frag = recortar_en_limite(frag, 700)
            out.append(
                IdentificacionCD(
                    frag,
                    None,
                    True,
                    FUENTE_ABIERTO,
                    recortar_en_limite(frag, 700),
                    et,
                    verbo_u,
                    vid,
                )
            )
    return out


def evaluar_muestras(muestras_dir: Path, *, usar_llm: bool = True) -> int:
    from expediente_md import parsear_expediente_md

    archivos = sorted(muestras_dir.glob("*.json"))
    if not archivos:
        print(f"No hay JSON en {muestras_dir}")
        return 1

    from app.clasificador.engine_adapter import CatalogEngineAdapter
    from app.infrastructure.db.session import create_db_engine

    db_engine = create_db_engine()
    engine = CatalogEngineAdapter(db_engine)
    ok = 0
    total = 0
    fallos: list[str] = []
    try:
        for path in archivos:
            data = json.loads(path.read_text(encoding="utf-8"))
            rad = data.get("radicado") or path.stem
            try:
                md_path = _buscar_md(rad, path)
            except FileNotFoundError as exc:
                print(f"{path.name}: {exc}")
                continue
            docs = {d.nombre: d for d in parsear_expediente_md(md_path.read_text(encoding="utf-8"))}
            grupos: dict[tuple[str, str, str], dict[str, Any]] = {}
            for fila in data.get("anotaciones") or []:
                nombre = fila.get("documento_nombre") or ""
                tipo = (fila.get("tipo_documento") or "").strip().upper()
                verbo = (fila.get("verbo") or "").strip().upper()
                if not nombre or tipo == ANEXO or not verbo:
                    continue
                g = grupos.setdefault(
                    (nombre, tipo, verbo),
                    {"catalogo": set(), "abiertos": 0, "verbo_id": fila.get("verbo_id")},
                )
                if fila.get("complemento_directo_id"):
                    g["catalogo"].add((fila.get("complemento_directo") or "").strip().upper())
                else:
                    g["abiertos"] += 1

            print(f"\n=== {path.name} ===")
            for (nombre, tipo, verbo), meta in grupos.items():
                total += 1
                doc = docs.get(nombre)
                if doc is None:
                    stem = Path(nombre).name
                    doc = next((d for d in docs.values() if Path(d.nombre).name == stem), None)
                if doc is None:
                    print(f"  {nombre}: ausente")
                    fallos.append(f"{rad}/{nombre} ausente")
                    continue
                pred = identificar_complementos_directos(
                    tipo,
                    verbo,
                    _texto_doc(doc),
                    verbo_id=meta.get("verbo_id"),
                    nombre_pdf=nombre,
                    usar_llm=usar_llm,
                    engine=engine,
                )
                pred_cat = {p.complemento for p in pred if p.complemento and not p.texto_libre}
                pred_abiertos = sum(1 for p in pred if p.texto_libre)
                gold_cat = meta["catalogo"]
                faltan = gold_cat - pred_cat
                if gold_cat:
                    coincide = not faltan
                else:
                    coincide = pred_abiertos >= 1 or pred_abiertos == meta["abiertos"]
                    if meta["abiertos"] and pred_abiertos == 0:
                        coincide = False
                marca = "OK" if coincide else "DIFF"
                if coincide:
                    ok += 1
                else:
                    fallos.append(
                        f"{rad}/{nombre} [{tipo} {verbo}]: gold={sorted(gold_cat)} "
                        f"pred={sorted(pred_cat)} abiertos gold={meta['abiertos']} pred={pred_abiertos}"
                    )
                extra = sorted(pred_cat - gold_cat)
                extra_txt = f" extra={extra}" if extra else ""
                print(
                    f"  {marca} {nombre} [{tipo} {verbo}] "
                    f"gold={sorted(gold_cat)} pred={sorted(pred_cat)} "
                    f"abiertos={pred_abiertos}/{meta['abiertos']}{extra_txt}"
                )
    finally:
        try:
            db_engine.dispose()
        except Exception:
            pass

    print(f"\nGrupos: {ok}/{total} recuperan los CD de catálogo (o ítems abiertos)")
    if fallos:
        print("Diferencias:")
        for f in fallos:
            print(f"  - {f}")
    return 0 if ok == total and total else 1


def _cli(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Identifica complementos directos SVP.")
    parser.add_argument("--tipo", default="")
    parser.add_argument("--verbo", default="")
    parser.add_argument("--file", type=Path)
    parser.add_argument("--texto", default="")
    parser.add_argument("--muestras", nargs="?", const=True, default=False)
    parser.add_argument("--sin-llm", action="store_true")
    args = parser.parse_args(argv)

    if args.muestras is not False:
        carpeta = (
            Path(args.muestras)
            if isinstance(args.muestras, str)
            else Path(__file__).parent / "muestras_manuales"
        )
        return evaluar_muestras(carpeta, usar_llm=not args.sin_llm)

    texto = args.texto
    nombre = ""
    if args.file:
        texto = args.file.read_text(encoding="utf-8", errors="replace")
        nombre = args.file.name
    if not texto.strip():
        parser.error("Pase --file, --texto o --muestras")
    tipo = args.tipo or identificar_documento(nombre, texto).tipo
    verbo = args.verbo
    if not verbo:
        hits_v = identificar_verbos(tipo, texto, nombre_pdf=nombre, usar_llm=not args.sin_llm)
        verbos = [h.verbo for h in hits_v if h.verbo]
    else:
        verbos = [verbo]
    hubo = False
    for v in verbos:
        hits = identificar_complementos_directos(
            tipo, v, texto, nombre_pdf=nombre, usar_llm=not args.sin_llm
        )
        for h in hits:
            hubo = True
            kind = "libre" if h.texto_libre else f"id={h.complemento_id}"
            print(f"tipo={tipo} verbo={v} cd={h.complemento!r} {kind} fuente={h.fuente}")
    return 0 if hubo else 1


if __name__ == "__main__":
    sys.exit(_cli())
