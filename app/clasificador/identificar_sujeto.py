"""Paso 2: sujeto emisor según el tipo de documento (paso 1).

Flujo: recortar la ventana del tipo → regex de esa regla → si la confianza
es baja, LLM solo con esa ventana. No ingesta salvo OFICIO + INTERVINIENTE
con crear_si_falta (RUES → core.interviniente).
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib import error, request

from app.clasificador.identificar_documento import (
    ANEXO,
    AUTO,
    CONSTANCIA,
    CORREO,
    DEMANDA,
    MEMORIAL,
    OFICIO,
    REFORMA,
    SENTENCIA,
    cuerpo_sobre_outlook,
    es_remision_al_juzgado,
    es_remision_notificacion_parte,
    es_testigo_notificacion_parte,
)
from app.clasificador.identificar_verbos import _es_respuesta_oficio

# svp.tipos_sujetos
SUJETO_INTERVINIENTE = "INTERVINIENTE"
SUJETO_JUEZ = "JUEZ"
SUJETO_TRIBUNAL = "TRIBUNAL"
SUJETO_SECRETARIA_JUZGADO = "SECRETARÍA DEL JUZGADO"
SUJETO_SECRETARIA_TRIBUNAL = "SECRETARÍA DEL TRIBUNAL"

SUJETO_ID = {
    SUJETO_INTERVINIENTE: 1,
    SUJETO_JUEZ: 2,
    SUJETO_TRIBUNAL: 3,
    SUJETO_SECRETARIA_JUZGADO: 4,
    SUJETO_SECRETARIA_TRIBUNAL: 5,
}

DOC_CC = 1
DOC_NIT = 4
UMBRAL_DEFAULT = 0.65

Extractor = Callable[..., Optional[Dict[str, Any]]]
Marca = Tuple[str, int]  # (texto, caracteres extra tras el hallazgo)


# ---------------------------------------------------------------------------
# Datos
# ---------------------------------------------------------------------------


@dataclass
class CandidatoInterviniente:
    """Campos alineados a core.interviniente para match o futura ingesta."""

    nombre_completo: str
    tipo_persona: str = "Juridica"
    primer_nombre: Optional[str] = None
    segundo_nombre: Optional[str] = None
    primer_apellido: Optional[str] = None
    segundo_apellido: Optional[str] = None
    id_tipo_documento: Optional[int] = None
    numero_documento: Optional[str] = None
    correo: Optional[str] = None
    tarjeta_profesional: Optional[str] = None
    genero: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class IdentificacionSujeto:
    tipo_sujeto: str
    tipo_sujeto_id: int
    nombre_detectado: str
    rol_sugerido: Optional[str]
    interviniente_id: Optional[int]
    interviniente_nombre: Optional[str]
    juzgado_id: Optional[int]
    candidato: CandidatoInterviniente
    confianza: float
    metodo: str  # regex | llm | hibrido | vacio
    fragmento_fuente: str
    detalle: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "tipo_sujeto": self.tipo_sujeto,
            "tipo_sujeto_id": self.tipo_sujeto_id,
            "nombre_detectado": self.nombre_detectado,
            "rol_sugerido": self.rol_sugerido,
            "interviniente_id": self.interviniente_id,
            "interviniente_nombre": self.interviniente_nombre,
            "juzgado_id": self.juzgado_id,
            "candidato_interviniente": self.candidato.to_dict(),
            "confianza": round(self.confianza, 3),
            "metodo": self.metodo,
            "fragmento_fuente": self.fragmento_fuente,
            "detalle": self.detalle,
        }


# ---------------------------------------------------------------------------
# Texto
# ---------------------------------------------------------------------------


def _plano(texto: str) -> str:
    base = unicodedata.normalize("NFD", texto or "")
    sin_tilde = "".join(c for c in base if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", sin_tilde.lower()).strip()


def _limpia_nombre(nombre: str) -> str:
    nombre = re.sub(r"\s+", " ", (nombre or "").strip(" .,;:-\n\t"))
    nombre = re.sub(
        r"^(la |el |los |las |sociedad |empresa |comercial )+", "", nombre, flags=re.I
    )
    return nombre.strip(" .,;:")


def _digitos(texto: str) -> str:
    return re.sub(r"\D", "", texto or "")


def _cabeza(texto: str, n: int = 3500) -> str:
    return (texto or "")[:n]


def _sin_paginas_md(texto: str) -> str:
    return re.sub(r"^## Página \d+\s*", "", texto or "", flags=re.MULTILINE)


def _sin_ruido_ocr(texto: str) -> str:
    """Quita líneas de OCR-CID que tapan el membrete real."""
    lineas = [ln for ln in (texto or "").splitlines() if ln.count("(cid:") < 2]
    return "\n".join(lineas)


def _es_correo(texto: str) -> bool:
    cabeza = _plano(texto[:2500])
    if any(
        m in cabeza
        for m in ("outlook", "bandeja de entrada", "certificado de notificacion electronica")
    ):
        return True
    if re.search(r"(?:^|\n)\s*(?:desde|de|from)\s*[:\-].{0,80}@", texto[:2500], re.I):
        if re.search(r"(?:^|\n)\s*(?:para|to)\s*[:\-]", texto[:2500], re.I):
            return True
    return False


def _extraccion(
    nombre: str,
    *,
    tipo_sujeto: str = SUJETO_INTERVINIENTE,
    rol: Optional[str] = None,
    confianza: float = 0.8,
    fragmento: str = "",
    nit: Optional[str] = None,
    cc: Optional[str] = None,
    correo: Optional[str] = None,
    **extra: Any,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "nombre": nombre,
        "tipo_sujeto": tipo_sujeto,
        "rol": rol,
        "confianza": confianza,
        "fragmento": (fragmento or "")[:400],
    }
    if nit:
        out["nit"] = nit
    if cc:
        out["cc"] = cc
    if correo:
        out["correo"] = correo
    out.update(extra)
    return out


def _cortar_hasta(
    texto: str,
    marcas: Sequence[Marca | str],
    n: int,
    min_pos: int = 0,
) -> str:
    t = _sin_paginas_md(texto).strip()
    corte = min(n, len(t))
    upper = t.upper()
    for item in marcas:
        marca, extra = item if isinstance(item, tuple) else (item, 0)
        i = upper.find(marca)
        if min_pos < i < corte:
            corte = min(corte, i + extra)
    return t[:corte].strip()


def _mejor_parrafo(
    ventana: str,
    min_chars: int = 80,
    max_chars: int = 1600,
    omitir: Sequence[str] = (),
) -> str:
    mejor = ""
    for bloque in re.split(r"\n\s*\n+", ventana or ""):
        limpio = re.sub(r"\s+", " ", bloque).strip()
        if len(limpio) < min_chars:
            continue
        pl = _plano(limpio)
        if any(m in pl for m in omitir):
            continue
        if len(limpio) > len(mejor):
            mejor = limpio
    if mejor:
        return mejor[:max_chars]
    return re.sub(r"\s+", " ", ventana or "")[:max_chars]


def _rfind_marca(texto: str, marcas: Sequence[str]) -> int:
    upper = (texto or "").upper()
    mejor = -1
    for marca in marcas:
        i = upper.rfind(marca)
        if i > mejor:
            mejor = i
    return mejor


def _fragmento_etiquetado(*bloques: Tuple[str, str]) -> str:
    partes: List[str] = []
    vistos: List[str] = []
    for etiqueta, texto in bloques:
        if not (texto or "").strip():
            continue
        p = _plano(texto)
        if p and any(p == v or (len(p) > 80 and p in v) for v in vistos):
            continue
        partes.append(f"{etiqueta}:\n{texto.strip()}")
        vistos.append(p)
    return "\n\n".join(partes)


# ---------------------------------------------------------------------------
# Ventanas por tipo (API usada también por pruebas_SVP)
# ---------------------------------------------------------------------------


def encabezado_auto(texto: str, n: int = 1100) -> str:
    return _cortar_hasta(
        texto,
        (("RESUELVE", 0), ("RADICADO", 90), ("EXPEDIENTE:", 80), ("VISTA LA DOCUMENTAL", 0)),
        n,
        min_pos=40,
    )


def pie_auto(texto: str, n: int = 1400) -> str:
    t = texto or ""
    i = _rfind_marca(t, ("FIRMADO POR", "NOTIFÍQUESE", "NOTIFIQUESE"))
    if i != -1:
        return t[i : i + n].strip()
    i = t.upper().rfind("RESUELVE")
    if i != -1:
        bloque = t[i:]
        return (bloque[-n:] if len(bloque) > n else bloque).strip()
    return t[-n:].strip()


def cuerpo_resolutivo_auto(texto: str, max_chars: int = 3500) -> str:
    t = texto or ""
    upper = t.upper()
    inicio = -1
    for marca in ("RESUELVE", "DECRETA"):
        i = upper.find(marca)
        if i != -1 and (inicio == -1 or i < inicio):
            inicio = i
    if inicio == -1:
        return t[:max_chars]
    fin = len(t)
    for marca in ("FIRMADO POR", "NOTIFÍQUESE", "NOTIFIQUESE Y"):
        j = upper.find(marca, inicio + 8)
        if j != -1:
            fin = min(fin, j)
    return t[inicio:fin][:max_chars].strip()


def fragmento_llm_auto(texto: str) -> str:
    return _fragmento_etiquetado(
        ("ENCABEZADO", encabezado_auto(texto)),
        ("PIE / FIRMA", pie_auto(texto)),
    ) or (texto or "")[:1200]


def encabezado_demanda(texto: str, n: int = 2800) -> str:
    return _cortar_hasta(
        texto,
        ("I. PRETENSIONES", "I.PRETENSIONES", "PRETENSIONES", "I. HECHOS", "\nHECHOS\n", "\nHECHOS "),
        n,
        min_pos=180,
    )


def primer_parrafo_demanda(texto: str) -> str:
    return _mejor_parrafo(
        encabezado_demanda(texto),
        min_chars=120,
        omitir=("acta individual de reparto",),
    )


def fragmento_llm_demanda(texto: str) -> str:
    return _fragmento_etiquetado(
        ("ENCABEZADO / PARTES", encabezado_demanda(texto)),
        ("PRIMER PÁRRAFO", primer_parrafo_demanda(texto)),
    ) or (texto or "")[:1500]


def encabezado_constancia(texto: str, n: int = 1100) -> str:
    return _cortar_hasta(
        texto,
        (
            ("INFORME SECRETARIAL", 90),
            ("CONSTANCIA SECRETARIAL", 90),
            ("FIRMADO POR", 0),
            ("INGRESA EL PRESENTE PROCESO", 90),
            ("INGRESA A DESPACHO", 90),
            ("INGRESA AL DESPACHO", 90),
        ),
        n,
        min_pos=15,
    )


def pie_constancia(texto: str, n: int = 1000) -> str:
    t = texto or ""
    i = t.upper().rfind("FIRMADO POR")
    if i != -1:
        return t[i : i + n].strip()
    firmas = [
        m
        for m in re.finditer(r"(?m)^.*\bSECRETARI[AO]S?\b.*$", t, re.I)
        if "SECRETARIAL" not in m.group(0).upper()
    ]
    if firmas:
        start = max(0, firmas[-1].start() - 160)
        return t[start : firmas[-1].end() + n].strip()
    return t[-min(n, len(t)) :].strip()


def fragmento_llm_constancia(texto: str) -> str:
    return _fragmento_etiquetado(
        ("ENCABEZADO", encabezado_constancia(texto)),
        ("FIRMA / SECRETARÍA", pie_constancia(texto)),
    ) or (texto or "")[:1200]


def encabezado_memorial(texto: str, n: int = 2200) -> str:
    return _cortar_hasta(
        texto,
        ("PETICIONES", "SOLICITUDES", "PRETENSIONES", "ANEXOS", "FUNDAMENTOS", "NOTIFICACIONES", "POR LO EXPUESTO"),
        n,
        min_pos=160,
    )


def primer_parrafo_memorial(texto: str) -> str:
    return _mejor_parrafo(encabezado_memorial(texto), min_chars=80, omitir=("outlook",))


def pie_memorial(texto: str, n: int = 1100) -> str:
    t = texto or ""
    upper = t.upper()
    cuerpo = t
    for marca in ("ESCRITURA PÚBLICA", "CERTIFICADO DE EXISTENCIA", "CÁMARA DE COMERCIO", "CAMARA DE COMERCIO"):
        j = upper.find(marca)
        if 600 < j:
            cuerpo = t[:j]
            break
    if len(cuerpo) > 10000:
        cuerpo = cuerpo[:8000] + "\n" + cuerpo[-1800:]
    i = _rfind_marca(cuerpo, ("DEL DESPACHO", "ATENTAMENTE", "CORDIALMENTE", "AL SEÑOR JUEZ", "APODERADO"))
    if i != -1:
        return cuerpo[max(0, i - 120) : i + n].strip()
    return cuerpo[-min(n, len(cuerpo)) :].strip()


def fragmento_llm_memorial(texto: str) -> str:
    return _fragmento_etiquetado(
        ("ENCABEZADO", encabezado_memorial(texto)),
        ("PRIMER PÁRRAFO", primer_parrafo_memorial(texto)),
        ("FIRMA", pie_memorial(texto)),
    ) or (texto or "")[:1500]


def fragmento_llm_oficio(texto: str) -> str:
    enc = _cortar_hasta(texto, (("ATENTAMENTE", 0), ("CORDIALMENTE", 0), ("FIRMADO POR", 0)), 1400, min_pos=40)
    pie = pie_auto(texto) if "FIRMADO POR" in (texto or "").upper() else (texto or "")[-800:]
    return _fragmento_etiquetado(("ENCABEZADO", enc), ("PIE", pie)) or (texto or "")[:1500]


# ---------------------------------------------------------------------------
# Patrones
# ---------------------------------------------------------------------------

_ORDINAL_JUZGADO = (
    r"(?:0*\d{1,3}|"
    r"PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO|SEXTO|S[EÉ]PTIMO|OCTAVO|NOVENO|"
    r"D[EÉ]CIMO|ONCE|DOCE|TRECE|CATORCE|QUINCE|DIECIS[EÉ]IS|DIECISIETE|"
    r"DIECIOCHO|DIECINUEVE|VEINTE|VEINTI\w+|TREINTA(?:\s+Y\s+\w+)?|"
    r"CUARENTA(?:\s+Y\s+\w+)?|CINCUENTA(?:\s+Y\s+\w+)?)"
)
_ESPECIALIDAD_JUZGADO = (
    r"(?:PEQUE[NÑ]AS\s+CAUSAS(?:\s+Y\s+COMPETENCIAS?\s+M[UÚ]LTIPLES?)?"
    r"|CIVIL(?:\s+MUNICIPAL)?(?:\s+(?:DE\s+|EN\s+)?ORALIDAD)?"
    r"|PROMISCUO(?:\s+MUNICIPAL)?|MUNICIPAL(?:\s+CIVIL)?"
    r"|LABORAL|FAMILIA|PENAL|CIRCUITO|ORALIDAD)"
)
_NOM_EMPRESA = (
    r"[A-ZÁÉÍÓÚÑ0-9][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]*"
    r"(?:\s+[A-ZÁÉÍÓÚÑ0-9][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]*){0,8}"
    r"(?:\s+S\.?\s*A\.?\s*S\.?|\s+S\.?\s*A\.?|\s+LTDA\.?|\s+SAS)?"
)

_RE_JUZGADO = re.compile(
    r"(?P<nom>(?:JUZGADO|JUZ\.?)\s+"
    rf"{_ORDINAL_JUZGADO}(?:\s+(?:DE|EN))?\s*{_ESPECIALIDAD_JUZGADO}(?:[^\n@]{{0,70}})?)",
    re.I,
)
_RE_JUZGADO_FIRMA = re.compile(
    r"(?P<nom>Juzgado\s+\d{1,3}\s+Peque[nñ]as\s+Causas[^\n]{0,80})",
    re.I,
)
_RE_JUZGADO_CIVIL_N = re.compile(
    r"(?P<nom>Juzgado\s+Municipal\s+Civil\s+\d{1,3}\s+Oral(?:[^\n]{0,40})?)",
    re.I,
)
_RE_JUZGADO_GEN = re.compile(
    r"(?P<nom>(?:JUZGADO|JUZ\.?)\s+(?:de\s+)?"
    r"(?:PEQUE[NÑ]AS\s+CAUSAS|CIVIL(?:\s+MUNICIPAL)?|MUNICIPAL(?:\s+CIVIL)?|PROMISCUO)[^\n@]{0,90})",
    re.I,
)
_RE_TRIBUNAL_SUPERIOR = re.compile(
    r"(?P<nom>TRIBUNAL\s+(?:SUPERIOR(?:\s+DEL?\s+DISTRITO(?:\s+JUDICIAL)?)?"
    r"|ADMINISTRATIVO|CONTENCIOSO(?:\s+ADMINISTRATIVO)?)"
    r"(?:\s+(?:DEL?\s+DISTRITO(?:\s+JUDICIAL)?|DE\s+LA\s+SALA))?"
    r"(?:\s+DE\s+[A-ZÁÉÍÓÚÑ\.]+(?:\s+[A-ZÁÉÍÓÚÑ\.]+){0,6})?"
    r"(?:\s+SALA\s+[A-ZÁÉÍÓÚÑ]+(?:\s+[A-ZÁÉÍÓÚÑ]+){0,3})?)",
    re.I,
)
_RE_TRIBUNAL = re.compile(
    r"(?P<nom>TRIBUNAL\s+(?:SUPERIOR|[A-ZÁÉÍÓÚÑ0-9]+(?:\s+[A-ZÁÉÍÓÚÑ0-9]+){0,10})"
    r"(?:\s+DE\s+[A-ZÁÉÍÓÚÑ\.]+(?:\s+[A-ZÁÉÍÓÚÑ\.]+){0,4})?)",
    re.I,
)
_RE_NIT = re.compile(r"(?:N\.?\s*I\.?\s*T\.?|NIT)\s*(?:No\.?|Nro\.?|#|:)?\s*([\d.\-]+)", re.I)
_RE_CC = re.compile(
    r"(?:C\.?\s*C\.?|cedula(?:\s+de\s+ciudadania)?)\s*(?:N[°ºo\.]?|#|:)?\s*([\d.\-]+)",
    re.I,
)
_RE_TP = re.compile(r"(?:T\.?\s*P\.?|tarjeta\s+profesional)\s*(?:N[°ºo\.]?|#|:)?\s*([\d.\-]+)", re.I)
_RE_EMAIL = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)
# Prefijo genérico de entidad (no lista de marcas). El resto del nombre
# exige inicial mayúscula para no tragarse "en atención" / "Señor".
_RE_ENTIDAD_PREF = re.compile(
    r"(?i)\b("
    r"(?:Banco(?:lombia)?|Cooperativa(?:[ \t]+(?:de|del))?|Fiduciaria|Compa[ñn][ií]a)"
    r"(?:[ \t]+(?:de(?:[ \t]+(?:la|los))?|del|w))?"
    r"(?-i:(?:[ \t]+[A-ZÁÉÍÓÚÑ][A-Za-záéíóúñÁÉÍÓÚÑ.]{1,24}){0,5})"
    r")"
)
_RE_SOCIEDAD = re.compile(
    r"\b("
    r"[A-ZÁÉÍÓÚÑ][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]{2,}"
    r"(?:[ \t]+(?:[A-ZÁÉÍÓÚÑ0-9][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]{1,}|de|del|la|y|&)){0,6}"
    r"[ \t]+(?:S\.?\s*A\.?\s*S\.?|S\.?\s*A\.?|LTDA\.?)"
    r")\b"
)
_RE_BANCO_ARCHIVO = re.compile(
    r"(banco(?!s\b)[a-z0-9]*(?:[\s_\-]+[a-z0-9]+){0,3})"
)
_RE_RUBRO_ACTOR = re.compile(
    r"(?:^|\n)\s*(?:DEMANDANTE|EJECUTANTE|PARTE\s+ACTORA|ACCIONANTE)\s*[:.\-]?\s*([^\n]{3,120})",
    re.I,
)
_RE_RUBRO_DEMANDADO = re.compile(
    r"(?:^|\n)\s*(?:DEMANDADO|EJECUTADO|PARTE\s+DEMANDADA|ACCIONADO)\s*[:.\-]?\s*([^\n]{3,120})",
    re.I,
)
_RE_ACTA_DEMANDANTE = re.compile(
    r"(?:NIT|C[EÉ]DULA(?:\s+DE\s+CIUDADAN[IÍ]A)?)\s+([\d.\-]+)\s+"
    r"([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ0-9 .,&\-]{2,80}?)\s+DEMANDANTE",
    re.I,
)
_RE_EMPRESA_CON_NIT = re.compile(
    rf"(?P<nom>{_NOM_EMPRESA})"
    r"\.?,?\s+identificad[oa]\s+con\s+(?:NIT|Nit|N\.?\s*I\.?\s*T\.?)"
    r"\s*(?:No\.?|#|:)?\s*(?P<nit>[\d.\-]+)",
)
_RE_PARTE_TRAS_CALIDAD = re.compile(
    rf"(?:apoderad[oa]\s+(?:judicial\s+)?de|representante\s+legal\s+de|"
    rf"sociedad\s+comercial|a\s+favor\s+de(?:\s+la)?)\s+"
    rf"(?:la\s+)?(?:sociedad\s+(?:comercial\s+)?)?(?P<nom>{_NOM_EMPRESA})",
    re.I,
)
_RE_APODERADO_PARTE = re.compile(
    rf"apoderad[oa](?:\s+(?:judicial|sustitut[oa])){{0,2}}\s+de\s+(?:la\s+)?"
    rf"(?:parte\s+)?(?P<rol>actora|demandante|ejecutante|demandad[oa]|ejecutad[oa]|pasiva)"
    rf"(?:\s*:?\s*(?:la\s+)?(?:sociedad\s+(?:comercial\s+)?)?(?P<nom>{_NOM_EMPRESA})?)?",
    re.I,
)
_RE_COBRO_DE = re.compile(
    rf"para\s+el\s+cobro\s+de\s+(?:la\s+)?(?:sociedad\s+(?:comercial\s+)?)?(?P<nom>{_NOM_EMPRESA})",
    re.I,
)
_RE_REF_CONTRA = re.compile(
    r"(?:REF(?:ERENCIA)?|PROCESO)[^\n]{0,60}?\s+de\s+"
    r"(?P<actor>[A-ZÁÉÍÓÚÑ0-9][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]*"
    r"(?:\s+[A-ZÁÉÍÓÚÑ0-9][A-Za-záéíóúñÁÉÍÓÚÑ0-9&.\-]*){0,6}(?:\s+S\.?A\.?S\.?)?)\s+contra\s+",
    re.I,
)
_RE_FIRMA_APODERA = re.compile(
    rf"(?:^|\n)\s*apoderad[oa](?:\s+sustitut[oa])?(?:\s+judicial)?\s+de\s+(?:la\s+)?"
    rf"(?:parte\s+(?:actora|demandante|ejecutante|demandad[oa])\s*:?\s*)?"
    rf"(?:sociedad\s+(?:comercial\s+)?)?(?P<nom>{_NOM_EMPRESA})",
    re.I,
)
_RE_PERSONA = re.compile(
    r"\b([A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:\s+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+){1,4})\b"
    r"(?=,\s*mayor\s+de\s+edad|,?\s*identificad|\s+actuando|\s+obrando)",
    re.I,
)

_NOMBRES_INVALIDOS = frozenset(
    {
        "sas",
        "s.a.s",
        "s.a.s.",
        "s.a",
        "ltda",
        "bajo",
        "parte",
        "parte actora",
        "parte demandada",
        "parte demandante",
        "actora",
        "demandada",
        "demandado",
        "demandante",
        "ejecutado",
        "ejecutada",
        "ejecutante",
        "pasiva",
        "referencia",
        "radicado",
        "asunto",
    }
)


# ---------------------------------------------------------------------------
# Nombres de parte
# ---------------------------------------------------------------------------


def _limpiar_nombre_parte(nombre: str) -> str:
    nom = _limpia_nombre(nombre)
    nom = re.split(
        r"\s*(?:,|;|NIT|N\.?\s*I\.?\s*T|Nit|C\.?\s*C|identificad|DEMANDADO|"
        r"EJECUTADO|ACCIONADO|DEMANDANTE|ACCIONANTE|legalmente|"
        r"constituid|con\s+domicilio|para\b|en\s+contra|quien\b|"
        r"comedidamente|respetuosamente|me\s+dirijo)",
        nom,
        maxsplit=1,
        flags=re.I,
    )[0]
    nom = re.sub(r"^(?:NOMBRE|APELLIDO|PARTE)\s+", "", nom, flags=re.I)
    nom = re.sub(r"\s*/\s*ACCIONANTE.*$", "", nom, flags=re.I)
    nom = re.sub(r"\bSAS\b", "S.A.S.", nom, flags=re.I)
    # Colapsar sufijos societarios duplicados (ej. "S.A.S S.A.S." -> "S.A.S.")
    nom = re.sub(r"\bS\.?A\.?S\.?(?:\s+S\.?A\.?S\.?)+", "S.A.S.", nom, flags=re.I)
    nom = re.sub(r"\bS\.?A\.?(?:\s+S\.?A\.?)+", "S.A.", nom, flags=re.I)
    nom = re.sub(r"\bLTDA\.?(?:\s+LTDA\.?)+", "LTDA.", nom, flags=re.I)
    return _limpia_nombre(nom)


def _nombre_parte_valido(nombre: str) -> bool:
    if len(nombre or "") < 4:
        return False
    p = _plano(nombre)
    if p in _NOMBRES_INVALIDOS or p.startswith("parte "):
        return False
    if p.startswith(("juzgado", "juez", "tribunal", "senor", "señora")):
        return False
    if any(x in p for x in ("reparto", "apoderad", "tarjeta profesional", "cedula", "identificad")):
        return False
    return True


def _nit_cerca(ventana: str, nombre: str) -> Optional[str]:
    if not ventana:
        return None
    clave = _plano(nombre or "")[:22]
    for m in _RE_NIT.finditer(ventana):
        ctx = ventana[max(0, m.start() - 180) : min(len(ventana), m.end() + 30)]
        if clave and clave in _plano(ctx):
            dig = _digitos(m.group(1))
            if 7 <= len(dig) <= 12:
                return dig
    m = _RE_NIT.search(ventana)
    if m:
        dig = _digitos(m.group(1))
        if 7 <= len(dig) <= 12:
            return dig
    return None


def _mismo_nombre_parte(a: str, b: str) -> bool:
    pa = re.sub(r"[^a-z0-9]+", "", _plano(a or ""))
    pb = re.sub(r"[^a-z0-9]+", "", _plano(b or ""))
    if len(pa) < 4 or len(pb) < 4:
        return False
    return pa[:12] in pb or pb[:12] in pa


# ---------------------------------------------------------------------------
# Despacho (juzgado / tribunal)
# ---------------------------------------------------------------------------


def _normalizar_nombre_juzgado(nom: str) -> str:
    nom = _limpia_nombre(nom)
    nom = re.sub(r"\s+[a-z0-9._\-]+@[a-z0-9.\-]+\.[a-z]{2,}.*$", "", nom, flags=re.I)
    nom = re.sub(r"\s+[a-z]\d+[a-z0-9._\-]*$", "", nom, flags=re.I)
    m_dup = re.search(
        r"^((?:JUZGADO|JUZ\.?|TRIBUNAL)\b.+?)\s+(?:JUZGADO|JUZ\.?|TRIBUNAL)\b",
        nom,
        re.I,
    )
    if m_dup:
        nom = m_dup.group(1)
    nom = re.split(
        r"\s+(?:Bogot[aá]|Medell[ií]n|Barranquilla|Cali|Cartagena)\s+D\.?C\.?\s*,|"
        r"\s+\d{1,2}\s+de\s+\w+\s+de\s+\d{4}|"
        r"\s+EXPEDIENTE\s*:|\s+OFICIO\s+N|\s+INFORME\s+SECRETARIAL|"
        r"\s+CONSTANCIA\s+SECRETARIAL|\s+Outlook\b|\s+Reunidas\b|\s+RESUELVE\b",
        nom,
        maxsplit=1,
        flags=re.I,
    )[0]
    m = re.search(
        r"^((?:JUZGADO|JUZ\.?|TRIBUNAL)\b.*?(?:D\.?\s*C\.?|BOGOT[AÁ]|BARRANQUILLA|"
        r"MEDELL[IÍ]N|CALI|CARTAGENA|VALLE|ANTIOQUIA|ATL[AÁ]NTICO)\b\.?)",
        nom,
        re.I,
    )
    if m:
        nom = m.group(1)
    else:
        nom = re.sub(r"\bBOGOT[AÁ]\s+D\.?\s*$", "BOGOTÁ D.C.", nom, flags=re.I)
        nom = re.sub(r"\bD\.?\s*$", "D.C.", nom, flags=re.I)
    return _limpia_nombre(nom.replace(" .", "").strip(" ."))


def _buscar_nombre_despacho(ventana: str) -> Optional[Dict[str, Any]]:
    plano = re.sub(r"\s+", " ", ventana or "")
    for regex in (_RE_TRIBUNAL_SUPERIOR, _RE_TRIBUNAL):
        m = regex.search(plano)
        if not m:
            continue
        nom = _normalizar_nombre_juzgado(m.group("nom"))
        if len(nom) >= 12:
            return _extraccion(
                nom, tipo_sujeto=SUJETO_TRIBUNAL, rol="tribunal", fragmento=m.group(0)
            )
    for regex in (_RE_JUZGADO_FIRMA, _RE_JUZGADO_CIVIL_N, _RE_JUZGADO, _RE_JUZGADO_GEN):
        m = regex.search(plano)
        if not m:
            continue
        nom = _normalizar_nombre_juzgado(m.group("nom"))
        if len(nom) < 12:
            continue
        return _extraccion(nom, tipo_sujeto=SUJETO_JUEZ, rol="juzgado", fragmento=m.group(0))
    return None


def _puntuar_nombre_juzgado(nom: str) -> int:
    p = _plano(nom)
    score = 0
    if re.search(r"\d{1,3}|veintinueve|quince|doce|diecisiete", p):
        score += 3
    if "pequenas causas" in p or "civil municipal" in p or "oralidad" in p:
        score += 3
    if any(c in p for c in ("bogota", "medellin", "barranquilla", "cali", "antioquia", "atlantico")):
        score += 2
    if len(p) > 28:
        score += 1
    if p in {"juzgado pequenas causas", "juzgado municipal"}:
        score -= 4
    return score


def extraer_juzgado(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    hit = _buscar_nombre_despacho(re.sub(r"\s+", " ", _cabeza(texto, 2500)))
    if not hit:
        return None
    hit["confianza"] = 0.88
    return hit


def extraer_juzgado_auto(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    """Pie de firma y, si falta, encabezado."""
    candidatos: List[Dict[str, Any]] = []
    for zona, ventana, conf in (("pie", pie_auto(texto), 0.94), ("encabezado", encabezado_auto(texto), 0.9)):
        hit = _buscar_nombre_despacho(ventana)
        if hit:
            hit["confianza"] = conf
            hit["zona"] = zona
            candidatos.append(hit)
    if not candidatos:
        if re.search(r"\bjuzgado\b", _plano((texto or "")[:4000])):
            return _extraccion(
                "Juzgado",
                tipo_sujeto=SUJETO_JUEZ,
                rol="juzgado",
                confianza=0.72,
                fragmento=_cabeza(texto, 240),
                zona="fallback",
            )
        return None
    mejor = max(candidatos, key=lambda c: (_puntuar_nombre_juzgado(c["nombre"]), c["confianza"]))
    mejor["fragmento"] = f"{mejor.get('zona')}: {mejor.get('fragmento') or ''}"
    return mejor


def extraer_juzgado_sentencia(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    return extraer_juzgado_auto(texto) or extraer_juzgado(texto)


def _instancia_constancia(enc: str, pie: str, texto: str) -> Optional[str]:
    cabeza = _plano((enc or texto or "")[:700])
    piep = _plano(pie or "")
    for zona in (cabeza, piep, _plano((texto or "")[:1800])):
        if not zona:
            continue
        trib = bool(
            re.search(
                r"tribunal\s+(?:superior|administrativo|contencioso)|"
                r"secretaria\s+del?\s+tribunal|secretaria\s+de\s+la\s+sala|"
                r"\bsala\s+(?:civil|laboral|penal|familia|unica)\b",
                zona,
            )
        )
        juz = bool(re.search(r"\bjuzgado\b|\bjuz\b|secretaria\s+del?\s+juzgado", zona))
        if trib and not juz:
            return "tribunal"
        if juz and not trib:
            return "juzgado"
        if trib and juz:
            i_t, i_j = zona.find("tribunal"), zona.find("juzgado")
            return "tribunal" if i_t != -1 and (i_j == -1 or i_t < i_j) else "juzgado"
    return None


def extraer_secretaria_constancia(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    enc, pie = encabezado_constancia(texto), pie_constancia(texto)
    instancia = _instancia_constancia(enc, pie, texto)
    candidatos: List[Dict[str, Any]] = []
    for zona, ventana, conf in (("pie", pie, 0.93), ("encabezado", enc, 0.9)):
        hit = _buscar_nombre_despacho(ventana)
        if hit:
            candidatos.append({**hit, "confianza": conf, "zona": zona})
    if not candidatos and len(texto or "") < 2800:
        hit = _buscar_nombre_despacho(texto or "")
        if hit:
            candidatos.append({**hit, "confianza": 0.86, "zona": "cuerpo"})

    if instancia == "tribunal":
        preferidos = [c for c in candidatos if c.get("tipo_sujeto") == SUJETO_TRIBUNAL]
        if preferidos:
            candidatos = preferidos
    elif instancia == "juzgado":
        preferidos = [c for c in candidatos if c.get("tipo_sujeto") == SUJETO_JUEZ]
        if preferidos:
            candidatos = preferidos

    if candidatos:
        mejor = max(
            candidatos,
            key=lambda c: (_puntuar_nombre_juzgado(c["nombre"]), c.get("confianza") or 0),
        )
        es_trib = mejor.get("tipo_sujeto") == SUJETO_TRIBUNAL
        if instancia == "tribunal":
            es_trib = True
        elif instancia == "juzgado":
            es_trib = False
        tipo = SUJETO_SECRETARIA_TRIBUNAL if es_trib else SUJETO_SECRETARIA_JUZGADO
        nombre = mejor.get("nombre") or ""
        if es_trib and mejor.get("tipo_sujeto") != SUJETO_TRIBUNAL and "tribunal" not in _plano(nombre):
            nombre = "Secretaría del tribunal"
        if not es_trib and mejor.get("tipo_sujeto") != SUJETO_JUEZ and "juzgado" not in _plano(nombre):
            nombre = "Secretaría del juzgado"
        return _extraccion(
            nombre,
            tipo_sujeto=tipo,
            rol="secretaria",
            confianza=min(0.94, float(mejor.get("confianza") or 0.88) + 0.02),
            fragmento=f"{mejor.get('zona')}: {mejor.get('fragmento') or ''}",
            instancia="tribunal" if es_trib else "juzgado",
            zona=mejor.get("zona"),
        )

    if instancia == "tribunal":
        return _extraccion(
            "Secretaría del tribunal",
            tipo_sujeto=SUJETO_SECRETARIA_TRIBUNAL,
            rol="secretaria",
            confianza=0.72,
            fragmento=(enc or texto or "")[:300],
            instancia="tribunal",
        )
    secreto = bool(
        instancia == "juzgado"
        or re.search(
            r"constancia secretarial|informe secretarial|ingresa\s+(?:el presente proceso )?a(?:l)?\s+despacho",
            _plano(texto or ""),
        )
    )
    return _extraccion(
        "Secretaría del juzgado",
        tipo_sujeto=SUJETO_SECRETARIA_JUZGADO,
        rol="secretaria",
        confianza=0.74 if (instancia == "juzgado" or secreto) else 0.7,
        fragmento=(enc or texto or "")[:300],
        instancia="juzgado",
    )


# ---------------------------------------------------------------------------
# Partes (demanda / memorial)
# ---------------------------------------------------------------------------


def extraer_demandante_demanda(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    ventana = encabezado_demanda(texto)
    parrafo = primer_parrafo_demanda(texto)

    def hit(nom: str, frag: str, conf: float, via: str, nit: Optional[str] = None) -> Dict[str, Any]:
        return _extraccion(
            nom, rol="acreedor", confianza=conf, fragmento=frag, nit=nit, via=via
        )

    m = _RE_RUBRO_ACTOR.search(ventana)
    if m:
        nom = _limpiar_nombre_parte(m.group(1))
        if _nombre_parte_valido(nom):
            nit = _nit_cerca(ventana + "\n" + parrafo, nom)
            return hit(nom, m.group(0), 0.93 if nit else 0.86, "rubro", nit)

    m = _RE_ACTA_DEMANDANTE.search(ventana)
    if m:
        nom = _limpiar_nombre_parte(m.group(2))
        nit = _digitos(m.group(1)) or _nit_cerca(ventana, nom)
        if _nombre_parte_valido(nom):
            return hit(nom, m.group(0), 0.92 if nit else 0.84, "acta", nit)

    for fuente, etiqueta in ((parrafo, "parrafo"), (ventana, "encabezado")):
        m = _RE_EMPRESA_CON_NIT.search(fuente)
        if m:
            nom = _limpiar_nombre_parte(m.group("nom"))
            nit = _digitos(m.group("nit"))
            if _nombre_parte_valido(nom):
                return hit(nom, m.group(0), 0.92 if nit else 0.8, f"empresa_nit_{etiqueta}", nit)
        for m in _RE_PARTE_TRAS_CALIDAD.finditer(fuente):
            nom = _limpiar_nombre_parte(m.group("nom"))
            if not _nombre_parte_valido(nom):
                continue
            nit = _nit_cerca(fuente, nom)
            return hit(nom, m.group(0), 0.9 if nit else 0.8, f"calidad_{etiqueta}", nit)
        for m in _RE_SOCIEDAD.finditer(fuente):
            nom = _limpiar_nombre_parte(m.group(1))
            if not _nombre_parte_valido(nom) or "juzgado" in _plano(nom):
                continue
            nit = _nit_cerca(fuente, nom)
            return hit(nom, m.group(0), 0.82 if nit else 0.72, f"sociedad_{etiqueta}", nit)
        m = _RE_PERSONA.search(fuente)
        if m:
            nom = _limpiar_nombre_parte(m.group(1))
            ctx = _plano(fuente[m.start() : min(len(fuente), m.end() + 160)])
            if (
                _nombre_parte_valido(nom)
                and "apoderad" not in ctx
                and "tarjeta profesional" not in ctx
                and "t p " not in ctx
            ):
                return hit(nom, m.group(0), 0.84, f"persona_{etiqueta}")
    return None


def _rol_etiqueta_parte(etiqueta: str) -> Optional[str]:
    p = _plano(etiqueta or "")
    if any(x in p for x in ("demandad", "ejecutad", "pasiva")):
        return "deudor"
    if any(x in p for x in ("actora", "demandante", "ejecutante")):
        return "acreedor"
    return None


def _rol_memorial(texto: str) -> Optional[str]:
    p = _plano(texto or "")
    if re.search(
        r"apoderad[oa].{0,60}(parte demandad|parte ejecutad|parte pasiva|"
        r"el demandado|la demandada|el ejecutado|la ejecutada)",
        p,
    ) or re.search(
        r"(contestaci[oó]n de (la )?demanda|excepciones de m[eé]rito|"
        r"propongo excepciones|en representaci[oó]n de (la |el )?(demandad|ejecutad))",
        p,
    ):
        return "deudor"
    if re.search(
        r"apoderad[oa].{0,60}(parte actora|parte demandante|parte ejecutante|"
        r"el demandante|la demandante)",
        p,
    ) or "para el cobro de" in p:
        return "acreedor"
    return None


def extraer_parte_notificacion_litigio(
    texto: str, nombre_pdf: str = ""
) -> Optional[Dict[str, Any]]:
    """Demandante del cuerpo Litigio Virtual (testigo o remisión al juzgado).

    El remitente del certificado (p. ej. legal@recu.com.co) es el apoderado;
    el sujeto SVP es la parte. El rubro 'Demandante:' suele ir después del
    acuse SMTP, fuera del encabezado corto.
    """
    m = re.search(
        r"(?:DEMANDANTE|EJECUTANTE)\s*[:.\-]\s*([^\n]{3,120})",
        texto or "",
        re.I,
    )
    if not m:
        return None
    nom = _limpiar_nombre_parte(m.group(1))
    if not _nombre_parte_valido(nom):
        return None
    nit = _nit_cerca(texto or "", nom)
    return _extraccion(
        nom,
        rol="acreedor",
        confianza=0.92 if nit else 0.88,
        fragmento=m.group(0),
        nit=nit,
        via="demandante_notificacion_litigio",
    )


def _es_comunicacion_entidad(nombre_pdf: str, texto: str) -> bool:
    """Tercero (empleador, tránsito, banco) escribe al juzgado, no el apoderado."""
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:4000])
    if re.search(r"aport[ao]", n) and re.search(
        r"soporte|retencion|salarial|deposito|embargo", n
    ):
        return True
    return bool(
        re.search(r"ultimo descuento|retencion salarial", t)
        or re.search(r"comprobante de pago.{0,80}(?:deposito|retencion)", t)
        or re.search(r"comunico inscripci[oó]n de medida", t)
        or re.search(r"respuesta a (?:su |el |la )?comunicaci", t)
        or re.search(r"inscripci[oó]n.{0,40}embargo", t)
        or _es_respuesta_oficio(nombre_pdf, texto or "")
    )


def extraer_parte_memorial(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    """Parte que radica el memorial (demandante o demandado), no el abogado."""
    if es_testigo_notificacion_parte(nombre_pdf, texto) or es_remision_notificacion_parte(
        nombre_pdf, texto
    ):
        hit_n = extraer_parte_notificacion_litigio(texto, nombre_pdf)
        if hit_n:
            return hit_n
    if _es_comunicacion_entidad(nombre_pdf, texto):
        correo = extraer_correo(texto or "", nombre_pdf)
        if correo and correo.get("tipo_sujeto") == SUJETO_INTERVINIENTE:
            return correo
        cuerpo = cuerpo_sobre_outlook(texto or "")[:1800]
        ent = extraer_entidad(cuerpo, nombre_pdf)
        if ent and "juzgado" not in _plano(ent.get("nombre") or ""):
            return {**ent, "tipo_sujeto": SUJETO_INTERVINIENTE, "rol": ent.get("rol") or "entidad"}
    enc, parrafo, pie = encabezado_memorial(texto), primer_parrafo_memorial(texto), pie_memorial(texto)
    ventana = "\n".join(x for x in (enc, parrafo, pie) if x)
    rol = _rol_memorial(ventana)

    def hit(
        nom: str,
        frag: str,
        conf: float,
        via: str,
        rol_hit: Optional[str] = None,
        nit: Optional[str] = None,
        cc: Optional[str] = None,
    ) -> Dict[str, Any]:
        return _extraccion(
            nom,
            rol=rol_hit or rol or "acreedor",
            confianza=conf,
            fragmento=frag,
            nit=nit,
            cc=cc,
            via=via,
        )

    demandante = demandado = None
    m_act = _RE_RUBRO_ACTOR.search(enc) or _RE_RUBRO_ACTOR.search(ventana)
    if m_act:
        cand = _limpiar_nombre_parte(m_act.group(1))
        if _nombre_parte_valido(cand):
            demandante = cand
    m_dem = _RE_RUBRO_DEMANDADO.search(enc) or _RE_RUBRO_DEMANDADO.search(ventana)
    if m_dem:
        cand = _limpiar_nombre_parte(m_dem.group(1))
        if _nombre_parte_valido(cand):
            demandado = cand

    def rol_segun_nombre(nom: str, base: Optional[str]) -> Optional[str]:
        if demandado and _mismo_nombre_parte(nom, demandado):
            return "deudor"
        if demandante and _mismo_nombre_parte(nom, demandante):
            return "acreedor"
        return base

    for fuente, etiqueta in ((parrafo, "parrafo"), (enc, "encabezado"), (pie, "firma")):
        m = _RE_APODERADO_PARTE.search(fuente)
        if m:
            rol_hit = _rol_etiqueta_parte(m.group("rol") or "")
            nom = _limpiar_nombre_parte(m.group("nom") or "")
            if _nombre_parte_valido(nom):
                nit = _nit_cerca(ventana, nom)
                return hit(nom, m.group(0), 0.93 if nit else 0.88, f"apoderado_parte_{etiqueta}", rol_hit, nit)
            if rol_hit == "deudor" and demandado:
                nit = _nit_cerca(ventana, demandado)
                return hit(demandado, m.group(0), 0.9 if nit else 0.84, f"apoderado_demandado_{etiqueta}", "deudor", nit)
            if rol_hit == "acreedor" and demandante:
                nit = _nit_cerca(ventana, demandante)
                return hit(demandante, m.group(0), 0.9 if nit else 0.84, f"apoderado_demandante_{etiqueta}", "acreedor", nit)

        m = _RE_COBRO_DE.search(fuente)
        if m:
            nom = _limpiar_nombre_parte(m.group("nom"))
            if _nombre_parte_valido(nom):
                nit = _nit_cerca(ventana, nom)
                return hit(nom, m.group(0), 0.92 if nit else 0.86, f"cobro_{etiqueta}", "acreedor", nit)

        m = _RE_EMPRESA_CON_NIT.search(fuente)
        if m:
            nom = _limpiar_nombre_parte(m.group("nom"))
            nit = _digitos(m.group("nit"))
            if _nombre_parte_valido(nom):
                return hit(nom, m.group(0), 0.92, f"empresa_nit_{etiqueta}", rol_segun_nombre(nom, rol) or "acreedor", nit)

        for m in _RE_PARTE_TRAS_CALIDAD.finditer(fuente):
            nom = _limpiar_nombre_parte(m.group("nom"))
            if not _nombre_parte_valido(nom):
                continue
            nit = _nit_cerca(ventana, nom)
            if demandado and _mismo_nombre_parte(nom, demandado) and rol != "acreedor":
                return hit(nom, m.group(0), 0.9 if nit else 0.82, f"calidad_{etiqueta}", "deudor", nit)
            return hit(
                nom,
                m.group(0),
                0.9 if nit else 0.82,
                f"calidad_{etiqueta}",
                rol_segun_nombre(nom, rol) or "acreedor",
                nit,
            )

    m = _RE_FIRMA_APODERA.search(pie)
    if m:
        nom = _limpiar_nombre_parte(m.group("nom"))
        if _nombre_parte_valido(nom):
            nit = _nit_cerca(ventana, nom)
            return hit(nom, m.group(0), 0.9 if nit else 0.84, "firma_apodera", rol_segun_nombre(nom, rol), nit)

    m = _RE_REF_CONTRA.search(enc)
    if m:
        nom = _limpiar_nombre_parte(m.group("actor"))
        if _nombre_parte_valido(nom):
            nit = _nit_cerca(ventana, nom)
            return hit(nom, m.group(0), 0.86 if nit else 0.8, "ref_contra", "acreedor", nit)

    if rol == "deudor" and demandado:
        nit = _nit_cerca(ventana, demandado)
        cc = None
        m_cc = _RE_CC.search(enc + "\n" + (m_dem.group(0) if m_dem else ""))
        if m_cc:
            cc = _digitos(m_cc.group(1))
        return hit(
            demandado,
            m_dem.group(0) if m_dem else demandado,
            0.88 if nit or cc else 0.8,
            "rubro_demandado",
            "deudor",
            nit,
            cc if not nit else None,
        )
    if demandante and rol != "deudor":
        nit = _nit_cerca(ventana, demandante)
        return hit(
            demandante,
            m_act.group(0) if m_act else demandante,
            0.88 if nit else 0.8,
            "rubro_demandante",
            "acreedor",
            nit,
        )
    m = _RE_PERSONA.search(parrafo or enc)
    if m:
        fuente_p = parrafo or enc
        nom = _limpiar_nombre_parte(m.group(1))
        ctx = _plano(fuente_p[m.start() : min(len(fuente_p), m.end() + 160)])
        if (
            _nombre_parte_valido(nom)
            and "apoderad" not in ctx
            and "tarjeta profesional" not in ctx
        ):
            return hit(nom, m.group(0), 0.74, "persona_memorial", rol or "acreedor")
    return None


# ---------------------------------------------------------------------------
# Oficio / anexo / correo: entidad genérica (sin lista de bancos)
# ---------------------------------------------------------------------------


def extraer_correo(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    cabeza = _cabeza(texto, 3500)
    remitente = correo = None
    m = re.search(r"(?:Desde|De|From)\s*[:\s]\s*([^<\n]+?)\s*<([^>\n]+)>", cabeza, re.I)
    if not m:
        m = re.search(r"Desde([A-ZÁÉÍÓÚÑ][^<\n]*?)\s*<([^>\n]+)>", cabeza)
    if m:
        remitente, correo = _limpia_nombre(m.group(1)), m.group(2).strip()
    if not correo:
        m = _RE_EMAIL.search(cabeza)
        if m:
            correo = m.group(0)
    dominio = correo.split("@", 1)[1].lower() if correo and "@" in correo else ""
    asunto = ""
    m = re.search(r"(?:Asunto|Subject)\s*[:\s]\s*(.+)", cabeza, re.I)
    if m:
        asunto = m.group(1).strip()[:200]

    nombre = remitente or ""
    rol, confianza, tipo_sujeto = "remitente", 0.5, SUJETO_INTERVINIENTE
    if dominio.endswith(
        (
            "ramajudicial.gov.co",
            "cendoj.ramajudicial.gov.co",
            "notificacionesrj.gov.co",
        )
    ):
        tipo_sujeto, rol, confianza = SUJETO_SECRETARIA_JUZGADO, "secretaria", 0.8
        if not nombre or "@" in nombre:
            juz = extraer_juzgado(cabeza)
            nombre = juz["nombre"] if juz else (nombre or correo or "Secretaría del juzgado")
        else:
            confianza = 0.85
    elif dominio:
        rol = "banco" if "banco" in dominio else "entidad"
        confianza = 0.75 if remitente else 0.6
        if not nombre:
            nombre = dominio.split(".")[0].replace("-", " ").title()

    if not nombre and not correo:
        return None
    return _extraccion(
        nombre or correo,
        tipo_sujeto=tipo_sujeto,
        rol=rol,
        confianza=confianza,
        fragmento=cabeza[:400],
        correo=correo,
        dominio=dominio,
        asunto=asunto,
    )


def _nombre_entidad_valido(nombre: str) -> bool:
    p = _plano(nombre)
    if p in {"banco", "bancos", "cooperativa", "fiduciaria", "compania", "compañia", "w"}:
        return False
    if p.endswith((" de", " del", " de la", " de los")) and len(p.split()) <= 2:
        return False
    if p.startswith("banco"):
        return len(p) >= 6
    return _nombre_parte_valido(nombre) and len(p) >= 8


def extraer_entidad(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    """Razón social o 'Banco/Cooperativa/…' en membrete o archivo. Sin marcas fijas."""
    cabeza = _cabeza(_sin_ruido_ocr(_sin_paginas_md(texto)), 3500)

    m = _RE_ENTIDAD_PREF.search(cabeza)
    if m:
        nom = _limpia_nombre(m.group(1))
        if _nombre_entidad_valido(nom):
            rol = "banco" if _plano(nom).startswith("banco") else "entidad"
            return _extraccion(nom, rol=rol, confianza=0.82, fragmento=m.group(0))

    m = _RE_SOCIEDAD.search(cabeza)
    if m:
        nom = _limpia_nombre(m.group(1))
        if _nombre_entidad_valido(nom) and "juzgado" not in _plano(nom):
            return _extraccion(nom, rol="entidad", confianza=0.72, fragmento=m.group(0))

    m = _RE_BANCO_ARCHIVO.search(_plano(nombre_pdf))
    if m:
        nom = m.group(1).replace("_", " ").replace("-", " ").title()
        if _nombre_entidad_valido(nom):
            return _extraccion(nom, rol="banco", confianza=0.75, fragmento=nombre_pdf)
    return None


def extraer_firmante_natural(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    ventana = _mejor_parrafo(_cabeza(texto, 2500), min_chars=80)
    m = _RE_PERSONA.search(ventana)
    if not m:
        return None
    nom = _limpia_nombre(m.group(1))
    cc = _digitos(m_cc.group(1)) if (m_cc := _RE_CC.search(ventana)) else None
    tp = _digitos(m_tp.group(1)) if (m_tp := _RE_TP.search(ventana)) else None
    return _extraccion(
        nom,
        rol="apoderado" if tp or "apoderad" in _plano(ventana[:500]) else "interviniente",
        confianza=0.7 if cc else 0.55,
        fragmento=ventana[:350],
        cc=cc,
        tp=tp,
    )


def _oficio_es_de_juzgado(texto: str) -> bool:
    cabeza = _plano(_cabeza(_sin_ruido_ocr(texto), 2000))
    if re.search(r"oficio(?:\s+civil)?\s*n(?:ro)?", cabeza) and (
        "juzgado" in cabeza[:400] or "rama judicial" in cabeza[:500]
    ):
        return True
    return "consejo superior de la judicatura" in cabeza[:500] and "oficio" in cabeza


def extraer_sujeto_oficio(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    limpio = _sin_ruido_ocr(texto)
    if _es_respuesta_oficio(nombre_pdf, limpio):
        correo = extraer_correo(limpio)
        if correo and correo.get("tipo_sujeto") != SUJETO_SECRETARIA_JUZGADO:
            return correo
        m_desde = re.search(
            r"(?:Desde|De|From)\s*[:\s]\s*([^<\n]+?)\s*<([^>]*@(?:(?!ramajudicial|cendoj)[^>])+)>",
            _cabeza(limpio, 2000),
            re.I,
        )
        if m_desde:
            nom = _limpia_nombre(m_desde.group(1))
            if _nombre_entidad_valido(nom) or len(nom) >= 8:
                return _extraccion(
                    nom,
                    rol="entidad",
                    confianza=0.86,
                    fragmento=m_desde.group(0),
                    correo=m_desde.group(2).strip(),
                )
        ent = extraer_entidad(_cabeza(limpio, 1800), nombre_pdf)
        if ent:
            return {**ent, "tipo_sujeto": SUJETO_INTERVINIENTE, "rol": ent.get("rol") or "entidad"}
        m = re.search(
            r"(?:Desde|De|From)\s*[:\s]\s*([^<\n]+?)\s*<([^>]*@(?:(?!ramajudicial|cendoj)[^>])+)>",
            limpio,
            re.I,
        )
        if m:
            nom = _limpia_nombre(m.group(1))
            if _nombre_entidad_valido(nom) or len(nom) >= 8:
                return _extraccion(nom, rol="entidad", confianza=0.8, fragmento=m.group(0), correo=m.group(2).strip())
    if _oficio_es_de_juzgado(limpio) and not _es_respuesta_oficio(nombre_pdf, limpio):
        juz = extraer_juzgado_auto(limpio) or extraer_juzgado(limpio)
        if juz:
            return {
                **juz,
                "tipo_sujeto": SUJETO_SECRETARIA_JUZGADO,
                "rol": "secretaria",
                "confianza": max(0.88, float(juz.get("confianza") or 0.88)),
            }
        return _extraccion(
            "Secretaría del juzgado",
            tipo_sujeto=SUJETO_SECRETARIA_JUZGADO,
            rol="secretaria",
            confianza=0.78,
            fragmento=_cabeza(limpio, 300),
        )
    if _es_correo(limpio):
        correo = extraer_correo(limpio)
        if correo and float(correo.get("confianza") or 0) >= 0.55:
            return correo
    return extraer_entidad(limpio, nombre_pdf) or extraer_firmante_natural(limpio)


def extraer_sujeto_anexo(texto: str, nombre_pdf: str = "") -> Optional[Dict[str, Any]]:
    if _es_correo(texto):
        correo = extraer_correo(texto)
        if correo:
            return correo
    return extraer_entidad(texto, nombre_pdf)


# ---------------------------------------------------------------------------
# Registro de reglas por tipo
# ---------------------------------------------------------------------------

EXTRACTORES: Dict[str, Extractor] = {
    AUTO: extraer_juzgado_auto,
    SENTENCIA: extraer_juzgado_sentencia,
    CONSTANCIA: extraer_secretaria_constancia,
    DEMANDA: extraer_demandante_demanda,
    MEMORIAL: extraer_parte_memorial,
    REFORMA: extraer_parte_memorial,
    OFICIO: extraer_sujeto_oficio,
    ANEXO: extraer_sujeto_anexo,
    CORREO: extraer_correo,
}

FRAGMENTO_LLM: Dict[str, Callable[[str], str]] = {
    AUTO: fragmento_llm_auto,
    SENTENCIA: fragmento_llm_auto,
    CONSTANCIA: fragmento_llm_constancia,
    DEMANDA: fragmento_llm_demanda,
    MEMORIAL: fragmento_llm_memorial,
    REFORMA: fragmento_llm_memorial,
    OFICIO: fragmento_llm_oficio,
    ANEXO: fragmento_llm_oficio,
}

PROMPT_EXTRA: Dict[str, str] = {
    AUTO: (
        "Este AUTO solo trae encabezado y pie de firma. El nombre del "
        "juzgado/tribunal está en el membrete inicial o junto a 'Firmado Por'."
    ),
    SENTENCIA: (
        "Esta SENTENCIA solo trae encabezado y pie de firma. El sujeto es el "
        "juzgado o tribunal que la emite."
    ),
    DEMANDA: (
        "Solo encabezado y párrafo de partes. El sujeto es el DEMANDANTE o "
        "EJECUTANTE, no el abogado ni el demandado. Incluye NIT o cédula si aparecen."
    ),
    CONSTANCIA: (
        "Encabezado y firma de una CONSTANCIA SECRETARIAL. El sujeto es la SECRETARÍA "
        "que la expide. TRIBUNAL o SALA → SECRETARÍA DEL TRIBUNAL; JUZGADO → "
        "SECRETARÍA DEL JUZGADO. nombre = nombre del despacho."
    ),
    MEMORIAL: (
        "Encabezado, primer párrafo y firma. El sujeto es la PARTE que radica "
        "(demandante=acreedor o demandado=deudor), no el abogado. "
        "El pie puede decir 'Apoderado de …'."
    ),
    REFORMA: (
        "Igual que un memorial: la parte representada que reforma la demanda, no el abogado."
    ),
    OFICIO: (
        "Si el oficio lo expide el juzgado, el sujeto es ese despacho. Si responde una "
        "entidad (banco, central de riesgo, empresa), el sujeto es esa entidad, leída "
        "del membrete o de la firma; no inventes nombres."
    ),
}


def extraer_por_tipo(
    tipo_documento: str, texto: str, nombre_pdf: str = ""
) -> Optional[Dict[str, Any]]:
    fn = EXTRACTORES.get((tipo_documento or "").strip().upper())
    if fn is None:
        return extraer_juzgado(texto) or extraer_entidad(texto, nombre_pdf)
    return fn(texto, nombre_pdf)


# ---------------------------------------------------------------------------
# Candidato + match en BD
# ---------------------------------------------------------------------------


def _partir_nombre_natural(nombre: str) -> Dict[str, Optional[str]]:
    partes = [p for p in _limpia_nombre(nombre).split() if p]
    if len(partes) >= 4:
        return {
            "primer_nombre": partes[0],
            "segundo_nombre": partes[1],
            "primer_apellido": partes[2],
            "segundo_apellido": " ".join(partes[3:]),
        }
    if len(partes) == 3:
        return {
            "primer_nombre": partes[0],
            "segundo_nombre": None,
            "primer_apellido": partes[1],
            "segundo_apellido": partes[2],
        }
    if len(partes) == 2:
        return {
            "primer_nombre": partes[0],
            "segundo_nombre": None,
            "primer_apellido": partes[1],
            "segundo_apellido": None,
        }
    return {
        "primer_nombre": partes[0] if partes else nombre,
        "segundo_nombre": None,
        "primer_apellido": None,
        "segundo_apellido": None,
    }


def _es_juridica(nombre: str, nit: Optional[str] = None, rol: Optional[str] = None) -> bool:
    if nit or rol in {"juzgado", "tribunal", "secretaria", "banco", "entidad"}:
        return True
    p = _plano(nombre)
    compact = re.sub(r"[^a-z0-9]+", "", p)
    return any(x in p for x in ("s.a.s", "s.a", "s a s", "ltda", "banco", "cooperativa", "juzgado", "tribunal", "secretar")) or any(
        x in compact for x in ("sas", "sa", "ltda", "banco", "juzgado")
    )


def _candidato_desde_extraccion(ext: Dict[str, Any]) -> CandidatoInterviniente:
    nombre = _limpia_nombre(ext.get("nombre") or "")
    nit, cc, correo = ext.get("nit"), ext.get("cc"), ext.get("correo")
    if _es_juridica(nombre, nit, ext.get("rol")):
        bits = nombre.split()
        return CandidatoInterviniente(
            nombre_completo=nombre,
            tipo_persona="Juridica",
            primer_nombre=bits[0] if bits else None,
            segundo_nombre=" ".join(bits[1:]) if len(bits) > 1 else None,
            id_tipo_documento=DOC_NIT if nit else None,
            numero_documento=nit,
            correo=correo,
            genero="Otro",
        )
    partes = _partir_nombre_natural(nombre)
    return CandidatoInterviniente(
        nombre_completo=nombre,
        tipo_persona="Natural",
        primer_nombre=partes["primer_nombre"],
        segundo_nombre=partes["segundo_nombre"],
        primer_apellido=partes["primer_apellido"],
        segundo_apellido=partes["segundo_apellido"],
        id_tipo_documento=DOC_CC if cc else None,
        numero_documento=cc,
        correo=correo,
        tarjeta_profesional=ext.get("tp"),
    )


def _match_en_partes(
    candidato: CandidatoInterviniente, partes: Optional[Dict[str, Any]]
) -> Optional[Dict[str, Any]]:
    """Fallback local si judicial no respondió; misma idea que catalogo_lookups."""
    objetivo = _plano(candidato.nombre_completo)
    if len(objetivo) < 5 or not partes:
        return None
    candidatos: List[Tuple[str, Dict[str, Any]]] = []
    for rol in ("acreedor", "deudor"):
        parte = partes.get(rol)
        if isinstance(parte, dict) and parte.get("id") is not None:
            candidatos.append((rol, parte))
    for rol_lista, rol in (("acreedores", "acreedor"), ("deudores", "deudor")):
        for parte in partes.get(rol_lista) or []:
            if isinstance(parte, dict) and parte.get("id") is not None:
                candidatos.append((rol, parte))
    for rol, parte in candidatos:
        nombre = _plano(parte.get("nombre") or "")
        if not nombre:
            continue
        if objetivo == nombre or objetivo in nombre or nombre in objetivo:
            return {"id": parte["id"], "nombre": parte["nombre"], "rol": rol, "fuente": "partes_proceso"}
    return None


def _buscar_interviniente(
    engine: Any,
    candidato: CandidatoInterviniente,
    partes_proceso: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Flujo: judicial → core (permisos). Sin SQL directo a core desde SVP."""
    if engine is not None and hasattr(engine, "buscar_interviniente_catalogo"):
        hit = engine.buscar_interviniente_catalogo(
            numero_documento=candidato.numero_documento,
            nombre=candidato.nombre_completo,
            partes_proceso=partes_proceso,
        )
        if hit:
            return hit
    return _match_en_partes(candidato, partes_proceso) if partes_proceso else None


_ORDINALES = {
    "primero": "1",
    "segundo": "2",
    "tercero": "3",
    "cuarto": "4",
    "quinto": "5",
    "sexto": "6",
    "septimo": "7",
    "octavo": "8",
    "noveno": "9",
    "decimo": "10",
    "once": "11",
    "doce": "12",
    "trece": "13",
    "catorce": "14",
    "quince": "15",
    "dieciseis": "16",
    "diecisiete": "17",
    "dieciocho": "18",
    "diecinueve": "19",
    "veinte": "20",
    "veintiuno": "21",
    "veintidos": "22",
    "veintitres": "23",
    "veinticuatro": "24",
    "veinticinco": "25",
    "veintiseis": "26",
    "veintisiete": "27",
    "veintiocho": "28",
    "veintinueve": "29",
    "treinta": "30",
}


def _numero_juzgado(nombre: str) -> Optional[str]:
    plano = _plano(nombre)
    m = re.search(r"juzgado\s+(\d{1,3})\b", plano) or re.search(r"\bcivil\s+(\d{1,3})\b", plano)
    if m:
        return str(int(m.group(1)))
    for palabra, num in _ORDINALES.items():
        if re.search(rf"\bjuzgado\s+{palabra}\b", plano) or re.search(rf"\b{palabra}\s+civil\b", plano):
            return num
    if re.search(r"juzgado\s+cincuenta\s+y\s+seis", plano):
        return "56"
    return None


def _buscar_juzgado(engine: Any, nombre: str) -> Optional[Dict[str, Any]]:
    """Flujo: judicial.catalogo_juzgado vía API (permisos de judicial)."""
    if engine is None or not nombre:
        return None
    if hasattr(engine, "buscar_juzgado_catalogo"):
        return engine.buscar_juzgado_catalogo(nombre)
    return None


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------


def _ollama_opts() -> Tuple[int, int, int]:
    timeout, num_predict, retries = 120, 512, 2
    try:
        from config import Config

        timeout = Config.OLLAMA_TIMEOUT
        num_predict = Config.OLLAMA_NUM_PREDICT
        retries = Config.OLLAMA_RETRIES
    except Exception:
        pass
    return timeout, num_predict, retries


def _call_ollama_json(prompt: str, model: str, ollama_url: str) -> Dict[str, Any]:
    try:
        from app.clasificador.llm_cliente import completar_json

        return completar_json(
            "Responde solo JSON válido.",
            prompt,
            model=model,
            ollama_url=ollama_url,
        )
    except Exception:
        return {}


def _fragmento_llm_sujeto(tipo_documento: str, texto: str) -> str:
    fn = FRAGMENTO_LLM.get((tipo_documento or "").strip().upper())
    max_chars = 4500
    try:
        from config import Config

        max_chars = Config.OLLAMA_MAX_CHARS
    except Exception:
        pass
    bruto = fn(texto) if fn else (texto or "")
    return bruto[:max_chars]


def _prompt_sujeto(tipo_documento: str, texto: str) -> str:
    tipo = (tipo_documento or "").strip().upper()
    extra = PROMPT_EXTRA.get(tipo, "")
    extra_txt = f"\n{extra}" if extra else ""
    fragmento = _fragmento_llm_sujeto(tipo_documento, texto)
    return f"""
Eres un extractor jurídico colombiano. Devuelve SOLO JSON válido.
Identifica el sujeto emisor/principal del documento tipo "{tipo_documento}".
{extra_txt}

Reglas:
- AUTO o SENTENCIA → juzgado o tribunal que lo emite (encabezado o firma).
- CONSTANCIA SECRETARIAL → SECRETARÍA DEL JUZGADO o SECRETARÍA DEL TRIBUNAL
  según el despacho; el nombre es el del despacho.
- OFICIO del juzgado → juzgado; OFICIO de entidad → nombre de esa entidad
  (membrete o firma), sin inventar.
- DEMANDA → el demandante/ejecutante, nunca el apoderado.
- MEMORIAL, REFORMA A LA DEMANDA → la parte representada que radica
  (demandante=acreedor o demandado=deudor), nunca el abogado.
- Correo → remitente real (nombre y correo).

JSON requerido:
{{
  "tipo_sujeto": "INTERVINIENTE|JUEZ|TRIBUNAL|SECRETARÍA DEL JUZGADO|SECRETARÍA DEL TRIBUNAL",
  "nombre": "nombre completo detectado",
  "rol": "juzgado|tribunal|secretaria|acreedor|deudor|banco|remitente|entidad",
  "tipo_persona": "Natural|Juridica",
  "numero_documento": "solo dígitos o vacio",
  "id_tipo_documento": 1,
  "correo": "o vacio",
  "confianza": 0.0
}}
id_tipo_documento: 1=Cédula, 4=NIT, null si no hay.
confianza entre 0 y 1.

DOCUMENTO:
\"\"\"
{fragmento}
\"\"\"
""".strip()


def _normalizar_tipo_sujeto(raw: str) -> str:
    tipo = (raw or SUJETO_INTERVINIENTE).strip().upper()
    if tipo in SUJETO_ID:
        return tipo
    plano = _plano(tipo)
    if "secretaria" in plano and "tribunal" in plano:
        return SUJETO_SECRETARIA_TRIBUNAL
    if "secretaria" in plano:
        return SUJETO_SECRETARIA_JUZGADO
    if "tribunal" in plano:
        return SUJETO_TRIBUNAL
    if "juez" in plano or "juzgado" in plano:
        return SUJETO_JUEZ
    return SUJETO_INTERVINIENTE


def _llm_sujeto(
    tipo_documento: str,
    texto: str,
    *,
    model: str,
    ollama_url: str,
) -> Optional[Dict[str, Any]]:
    prompt = _prompt_sujeto(tipo_documento, texto)
    _, _, retries = _ollama_opts()
    data = None
    for intento in range(max(1, retries)):
        try:
            data = _call_ollama_json(prompt, model=model, ollama_url=ollama_url)
            break
        except (error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError, OSError):
            if intento + 1 >= max(1, retries):
                return None
    if not data:
        return None
    nombre = _limpia_nombre(str(data.get("nombre") or ""))
    if not nombre:
        return None
    try:
        conf_f = float(data.get("confianza")) if data.get("confianza") is not None else 0.6
    except (TypeError, ValueError):
        conf_f = 0.6
    num = _digitos(str(data.get("numero_documento") or "")) or None
    return _extraccion(
        nombre,
        tipo_sujeto=_normalizar_tipo_sujeto(str(data.get("tipo_sujeto") or "")),
        rol=data.get("rol") or "interviniente",
        confianza=max(0.0, min(1.0, conf_f)),
        fragmento=_cabeza(texto, 400),
        nit=num if str(data.get("id_tipo_documento")) == "4" or (num and len(num) >= 9) else None,
        cc=num if str(data.get("id_tipo_documento")) == "1" else None,
        correo=(data.get("correo") or None) or None,
        tipo_persona=data.get("tipo_persona"),
        metodo="llm",
    )


# ---------------------------------------------------------------------------
# API pública
# ---------------------------------------------------------------------------


def _vacio(tipo_documento: str, texto: str) -> IdentificacionSujeto:
    t = (tipo_documento or "").upper()
    tipo_sujeto = SUJETO_INTERVINIENTE
    if t in {AUTO, SENTENCIA}:
        tipo_sujeto = SUJETO_JUEZ
    elif t == CONSTANCIA:
        tipo_sujeto = (
            SUJETO_SECRETARIA_TRIBUNAL
            if _instancia_constancia(encabezado_constancia(texto), pie_constancia(texto), texto) == "tribunal"
            else SUJETO_SECRETARIA_JUZGADO
        )
    return IdentificacionSujeto(
        tipo_sujeto=tipo_sujeto,
        tipo_sujeto_id=SUJETO_ID[tipo_sujeto],
        nombre_detectado="",
        rol_sugerido=None,
        interviniente_id=None,
        interviniente_nombre=None,
        juzgado_id=None,
        candidato=CandidatoInterviniente(nombre_completo=""),
        confianza=0.0,
        metodo="vacio",
        fragmento_fuente=_cabeza(texto, 200),
        detalle={"tipo_documento": tipo_documento},
    )


def identificar_sujeto(
    tipo_documento: str,
    texto: str,
    *,
    nombre_pdf: str = "",
    proceso_id: Optional[int] = None,
    engine: Any = None,
    partes_proceso: Optional[Dict[str, Any]] = None,
    usar_llm: bool = True,
    umbral_confianza: float = UMBRAL_DEFAULT,
    model: Optional[str] = None,
    ollama_url: Optional[str] = None,
    crear_si_falta: bool = False,
    authorization: Optional[str] = None,
) -> IdentificacionSujeto:
    """Identifica el sujeto emisor.

    Si el sujeto es INTERVINIENTE (p. ej. oficio) y no hay match en BD/partes,
    consulta RUES vía recu-api (solo con NIT/CC) y propone alta sin insertar
    en sandbox. ``crear_si_falta`` queda reservado; el micro no escribe en core.
    """
    _ = crear_si_falta  # no insertamos desde SVP; solo proponemos
    if engine is not None and proceso_id is not None and partes_proceso is None:
        try:
            partes_proceso = engine.partes_del_proceso(proceso_id)
        except Exception:
            partes_proceso = None

    if model is None or ollama_url is None:
        try:
            from config import Config

            model = model or Config.OLLAMA_MODEL
            ollama_url = ollama_url or Config.OLLAMA_URL
        except Exception:
            model = model or "hf.co/tarif2108/gemma-3-270m-json-extractor:latest"
            ollama_url = ollama_url or "http://localhost:11434"

    ext = extraer_por_tipo(tipo_documento, texto or "", nombre_pdf=nombre_pdf)
    metodo = "regex"
    if ext is None or float(ext.get("confianza") or 0) < umbral_confianza:
        if usar_llm and (texto or "").strip():
            llm = _llm_sujeto(tipo_documento, texto or "", model=model, ollama_url=ollama_url)
            if llm and (ext is None or float(llm.get("confianza") or 0) >= float(ext.get("confianza") or 0)):
                if ext is not None:
                    metodo = "hibrido"
                    for k in ("nit", "cc", "correo"):
                        if not llm.get(k) and ext.get(k):
                            llm[k] = ext[k]
                else:
                    metodo = "llm"
                ext = llm
            elif ext is None:
                return _vacio(tipo_documento, texto)
        elif ext is None:
            return _vacio(tipo_documento, texto)

    assert ext is not None
    tipo_sujeto = ext.get("tipo_sujeto") or SUJETO_INTERVINIENTE
    if tipo_sujeto not in SUJETO_ID:
        tipo_sujeto = SUJETO_INTERVINIENTE

    candidato = _candidato_desde_extraccion(ext)
    if ext.get("correo") and not candidato.correo:
        candidato.correo = ext["correo"]
    # nit/cc del extracto → numero_documento del candidato
    if not candidato.numero_documento:
        nit = ext.get("nit") or ext.get("cc")
        if nit:
            candidato.numero_documento = str(nit).strip()

    match = juzgado_id = detalle_juz = None
    if tipo_sujeto in {SUJETO_JUEZ, SUJETO_TRIBUNAL, SUJETO_SECRETARIA_JUZGADO, SUJETO_SECRETARIA_TRIBUNAL}:
        juz = _buscar_juzgado(engine, candidato.nombre_completo)
        if juz:
            juzgado_id = juz["id"]
            candidato.correo = candidato.correo or juz.get("correo")
            detalle_juz = juz
        match = _buscar_interviniente(engine, candidato, partes_proceso)
    else:
        match = _buscar_interviniente(engine, candidato, partes_proceso)

    rues_info: Optional[Dict[str, Any]] = None
    tipo_doc = (tipo_documento or "").strip().upper()
    if (
        tipo_sujeto == SUJETO_INTERVINIENTE
        and match is None
        and (
            (candidato.nombre_completo or "").strip()
            or (candidato.numero_documento or "").strip()
        )
        and tipo_doc in {OFICIO, MEMORIAL, DEMANDA, REFORMA, ANEXO, CORREO}
    ):
        from app.clasificador.consulta_interviniente_rues import (
            proponer_interviniente_desde_rues,
        )

        rues_info = proponer_interviniente_desde_rues(
            candidato,
            authorization=authorization,
        )
        if rues_info.get("interviniente_ya_en_bd"):
            pass
        propuesto = rues_info.get("interviniente_propuesto") or {}
        if propuesto.get("nombre_completo") and not (candidato.nombre_completo or "").strip():
            candidato.nombre_completo = propuesto["nombre_completo"]
        if propuesto.get("numero_documento") and not candidato.numero_documento:
            candidato.numero_documento = propuesto.get("numero_documento")

    rol = (match.get("rol") if match else None) or ext.get("rol")
    confianza = float(ext.get("confianza") or 0.5)
    if match:
        confianza = min(1.0, confianza + 0.08)
    if juzgado_id:
        confianza = min(1.0, confianza + 0.05)
    if rues_info and rues_info.get("rues_success") and rues_info.get("rues_elegido"):
        confianza = min(1.0, confianza + 0.05)

    return IdentificacionSujeto(
        tipo_sujeto=tipo_sujeto,
        tipo_sujeto_id=SUJETO_ID[tipo_sujeto],
        nombre_detectado=candidato.nombre_completo,
        rol_sugerido=rol,
        interviniente_id=match["id"] if match else None,
        interviniente_nombre=match["nombre"] if match else None,
        juzgado_id=juzgado_id,
        candidato=candidato,
        confianza=confianza,
        metodo=metodo,
        fragmento_fuente=str(ext.get("fragmento") or "")[:500],
        detalle={
            "tipo_documento": tipo_documento,
            "nombre_pdf": nombre_pdf or None,
            "juzgado_catalogo": detalle_juz,
            "extraccion_cruda": {k: v for k, v in ext.items() if k not in {"fragmento"} and v is not None},
            "interviniente_rues": rues_info,
        },
    )


def identificar_sujeto_batch(items: Sequence[Dict[str, Any]], **kwargs: Any) -> List[IdentificacionSujeto]:
    return [
        identificar_sujeto(
            it["tipo_documento"],
            it.get("texto") or "",
            nombre_pdf=it.get("nombre_pdf") or "",
            **kwargs,
        )
        for it in items
    ]
