"""Fecha de elaboración de la actuación (svp.actuaciones.fecha_actuacion).

Reglas según el tipo y cómo llegó el escrito:

- AUTO, SENTENCIA, CONSTANCIA y OFICIO del juzgado: firma electrónica
  («Documento generado en DD/MM/AAAA»). Si no hay, la fecha del encabezado
  (ciudad + día).
- MEMORIAL de remisión al juzgado (Outlook / aporte del testigo): fecha del
  correo a la secretaría, no la del envío a la contraparte.
- Testigo de Litigio Virtual (notificación personal por correo certificado):
  «Fecha de envío» del mensaje a la contraparte. Esa es la notificación.
- DEMANDA, REFORMA y demás memoriales: encabezado Outlook si el PDF es el
  sobre del envío al juzgado; si no, firma digital o fecha de ciudad en la
  cabeza del escrito. No se buscan fechas en anexos ni en pagarés.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from app.clasificador.identificar_documento import (
    AUTO,
    CONSTANCIA,
    DEMANDA,
    MEMORIAL,
    OFICIO,
    REFORMA,
    SENTENCIA,
    es_remision_notificacion_parte,
    es_testigo_notificacion_parte,
    identificar_documento,
    _RE_MAIL_JUZGADO,
    _bloque_outlook,
)

FUENTE_FIRMA = "firma_electronica"
FUENTE_CORREO = "correo"
FUENTE_ENVIO_CONTRAPARTE = "envio_contraparte"
FUENTE_REMISION = "remision_juzgado"
FUENTE_ENCABEZADO = "encabezado"
FUENTE_FIRMA_DIGITAL = "firma_digital"
FUENTE_VACIO = "vacio"

TIPOS_FIRMA_ELECTRONICA = frozenset({AUTO, SENTENCIA, CONSTANCIA})

_MESES_ES = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "septiembre": 9,
    "setiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}
_MESES_EN = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

# Pie de Rama Judicial: "Documento generado en 17/09/2024 01:14:32 PM"
_RE_GENERADO = re.compile(
    r"Documento\s+generado\s+en\s+(\d{1,2})/(\d{1,2})/(\d{2,4})",
    re.IGNORECASE,
)
_RE_FIRMA_BLOQUE = re.compile(
    r"firma\s+electr[oó]nica|c[oó]digo\s+de\s+verificaci[oó]n",
    re.IGNORECASE,
)

# Outlook impreso: "Fecha Lun 26/05/2025 13:38" / "Fecha: Mar 08/07/2025 12:38"
_RE_FECHA_OUTLOOK = re.compile(
    r"(?:^|\n)\s*Fecha\s*:?\s*(?:[A-Za-záéíóúñÁÉÍÓÚÑ]{2,10}\s+)?"
    r"(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b",
    re.IGNORECASE,
)
# "Enviado: domingo, 25 de mayo de 2025 8:00 p. m."
_RE_ENVIADO_ES = re.compile(
    r"(?:^|\n)\s*Enviado\s*:\s*(?:[A-Za-záéíóúñ]+,?\s+)?"
    r"(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})",
    re.IGNORECASE,
)
# "Sent: Thursday, June 5, 2025 4:11:40 PM"
_RE_SENT_EN = re.compile(
    r"(?:^|\n)\s*Sent\s*:\s*(?:[A-Za-z]+,?\s+)?"
    r"([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})",
    re.IGNORECASE,
)
# "Sent: Thu 02-Jul-2026 16:19"
_RE_SENT_EN_GUION = re.compile(
    r"(?:^|\n)\s*Sent\s*:\s*(?:[A-Za-z]+,?\s+)?"
    r"(\d{1,2})[/\-]([A-Za-z]{3,9})[/\-](\d{4})",
    re.IGNORECASE,
)

# Testigo Litigio Virtual: "Fecha de envío viernes, 24 de julio de 2026 11:46 a. m."
_RE_FECHA_ENVIO = re.compile(
    r"Fecha\s+de\s+env[ií]o\s*:?\s*(?:[A-Za-záéíóúñ]+,?\s+)?"
    r"(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})",
    re.IGNORECASE,
)
_RE_FECHA_NOTIFICACION = re.compile(
    r"Fecha\s+de\s+notificaci[oó]n\s*:?\s*"
    r"(?:(\d{4})-(\d{1,2})-(\d{1,2})"
    r"|(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})"
    r"|(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4}))",
    re.IGNORECASE,
)

_CIUDADES = (
    r"(?:Bogot[aá](?:\s+D\.?\s*C\.?)?|Medell[ií]n|Cali|Barranquilla|Cartagena|"
    r"San Jos[eé] de C[uú]cuta|C[uú]cuta|Palmira|Bucaramanga|Pereira|"
    r"Manizales|Ibagu[eé]|Neiva|Villavicencio|Pasto|Monter[ií]a|Valledupar|"
    r"Santa Marta|Sincelejo|Tunja|Popay[aá]n|Armenia|Florencia|Bello|"
    r"Itag[uü][ií]|Envigado|Soacha|Zipaquir[aá])"
)
_MESES_ALT = (
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre"
)
# "San José de Cúcuta, veintiocho (28) de octubre de 2025"
_RE_CIUDAD_FECHA = re.compile(
    rf"{_CIUDADES}[^\n]{{0,60}}?"
    rf"(?:[a-záéíóúñ]+\s+)?\(?(\d{{1,2}})\)?\s+de\s+({_MESES_ALT})\s+de\s+(\d{{4}})",
    re.IGNORECASE,
)
_RE_FIRMA_DIGITAL = re.compile(
    r"Firmado\s+digitalmente.{0,160}?(\d{4})-(\d{2})-(\d{2})",
    re.IGNORECASE | re.DOTALL,
)
_RE_PRESENTACION = re.compile(
    r"FECHA\s+PRESENTACI[OÓ]N\s*:?\s*(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})",
    re.IGNORECASE,
)
_RE_REPARTO = re.compile(
    r"FECHA\s+DE\s+REPARTO\s*:?\s*(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})",
    re.IGNORECASE,
)
_RE_FECHA_ACTA_ABREV = re.compile(
    r"(?:^|\n)\s*Fecha\s*:?\s*(\d{1,2})[/\-]([A-Za-záéíóúñ]{3,9})\.?\s*/?\s*(\d{4})",
    re.IGNORECASE,
)
# Informe secretarial: "En la fecha, 29 de noviembre de 2024, ingresa a despacho"
_RE_EN_LA_FECHA = re.compile(
    r"En la fecha,?\s+(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})",
    re.IGNORECASE,
)
_MESES_ABREV = {
    "ene": 1,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "sep": 9,
    "set": 9,
    "oct": 10,
    "nov": 11,
    "dic": 12,
}
@dataclass
class IdentificacionFecha:
    fecha: Optional[date]
    fuente: str
    fragmento: str
    metodo: str

    def iso(self) -> Optional[str]:
        return self.fecha.isoformat() if self.fecha else None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fecha"] = self.iso()
        return d


def _plano(texto: str) -> str:
    base = unicodedata.normalize("NFD", texto or "")
    sin_tilde = "".join(c for c in base if unicodedata.category(c) != "Mn")
    return sin_tilde.lower()


def _anio(raw: str) -> int:
    n = int(raw)
    if n < 100:
        return 2000 + n if n < 70 else 1900 + n
    return n


def _fecha(dia: int, mes: int, anio: int) -> Optional[date]:
    try:
        return date(anio, mes, dia)
    except ValueError:
        return None


def extraer_fecha_firma_electronica(texto: str) -> Optional[tuple[date, str]]:
    """Última marca «Documento generado en» (el pie de este PDF)."""
    t = texto or ""
    hallados = list(_RE_GENERADO.finditer(t))
    if not hallados:
        return None
    m = hallados[-1]
    fecha = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
    if not fecha:
        return None
    ini = max(0, m.start() - 80)
    return fecha, t[ini : m.end() + 20]


def _primera_fecha_correo(ventana: str) -> Optional[tuple[date, str, str]]:
    candidatos: list[tuple[int, date, str, str]] = []

    for m in _RE_FECHA_OUTLOOK.finditer(ventana):
        f = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
        if f:
            candidatos.append((m.start(), f, m.group(0).strip(), "outlook_fecha"))

    for m in _RE_ENVIADO_ES.finditer(ventana):
        mes = _MESES_ES.get(_plano(m.group(2)).strip())
        if not mes:
            continue
        f = _fecha(int(m.group(1)), mes, int(m.group(3)))
        if f:
            candidatos.append((m.start(), f, m.group(0).strip(), "enviado"))

    for m in _RE_SENT_EN.finditer(ventana):
        mes = _MESES_EN.get(m.group(1).lower())
        if not mes:
            continue
        f = _fecha(int(m.group(2)), mes, int(m.group(3)))
        if f:
            candidatos.append((m.start(), f, m.group(0).strip(), "sent"))

    for m in _RE_SENT_EN_GUION.finditer(ventana):
        mes = _MESES_EN.get(m.group(2).lower())
        if not mes:
            continue
        f = _fecha(int(m.group(1)), mes, int(m.group(3)))
        if f:
            candidatos.append((m.start(), f, m.group(0).strip(), "sent"))

    if not candidatos:
        m = re.search(
            r"(?:^|\n)(\d{1,2})/(\d{1,2})/(\d{2,4}),\s+\d{1,2}:\d{2}",
            ventana,
        )
        if m:
            f = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
            if f:
                return f, m.group(0).strip(), "outlook_impresion"
        return None
    candidatos.sort(key=lambda x: x[0])
    _, fecha, frag, metodo = candidatos[0]
    return fecha, frag, metodo


def extraer_fecha_correo(texto: str) -> Optional[tuple[date, str, str]]:
    """Fecha del sobre Outlook que remite el escrito al juzgado (solo la cabeza)."""
    return _primera_fecha_correo((texto or "")[:3500])


def extraer_fecha_envio_contraparte(texto: str) -> Optional[tuple[date, str, str]]:
    """Fecha en que Litigio Virtual envió el correo certificado al demandado."""
    t = texto or ""
    m = _RE_FECHA_ENVIO.search(t)
    if m:
        mes = _MESES_ES.get(_plano(m.group(2)).strip())
        if mes:
            f = _fecha(int(m.group(1)), mes, int(m.group(3)))
            if f:
                return f, m.group(0).strip(), "fecha_envio"
    m = _RE_FECHA_NOTIFICACION.search(t[:4000])
    if not m:
        return None
    if m.group(1):
        f = _fecha(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    elif m.group(4):
        f = _fecha(int(m.group(4)), int(m.group(5)), _anio(m.group(6)))
    else:
        mes = _MESES_ES.get(_plano(m.group(8) or "").strip())
        f = _fecha(int(m.group(7)), mes, int(m.group(9))) if mes else None
    if not f:
        return None
    return f, m.group(0).strip(), "fecha_notificacion"


_DIAS_PALABRA = (
    ("treinta y uno", 31),
    ("treinta", 30),
    ("veintinueve", 29),
    ("veintiocho", 28),
    ("veintisiete", 27),
    ("veintiseis", 26),
    ("veinticinco", 25),
    ("veinticuatro", 24),
    ("veintitres", 23),
    ("veintidos", 22),
    ("veintiuno", 21),
    ("veinte", 20),
    ("diecinueve", 19),
    ("dieciocho", 18),
    ("diecisiete", 17),
    ("dieciseis", 16),
    ("quince", 15),
    ("catorce", 14),
    ("trece", 13),
    ("doce", 12),
    ("once", 11),
    ("diez", 10),
    ("nueve", 9),
    ("ocho", 8),
    ("siete", 7),
    ("seis", 6),
    ("cinco", 5),
    ("cuatro", 4),
    ("tres", 3),
    ("dos", 2),
    ("primero", 1),
)
_ANIOS_PALABRA = (
    ("dos mil veintiocho", 2028),
    ("dos mil veintisiete", 2027),
    ("dos mil veintiseis", 2026),
    ("dos mil veinticinco", 2025),
    ("dos mil veinticuatro", 2024),
    ("dos mil veintitres", 2023),
)


def _fecha_es_de_titulo(antes: str) -> bool:
    """La fecha está en la escritura, el pagaré o la cámara, no en el encabezado del acto."""
    return bool(
        re.search(
            r"escritur|inscrit|constituid|notaria|camara de comercio|pagare|vencim",
            _plano(antes),
        )
    )


def _fecha_en_palabras(ventana: str) -> Optional[tuple[date, str]]:
    """«Popayán, dieciséis de julio de dos mil veintiséis»."""
    p = _plano(ventana)
    dias = "|".join(re.escape(n) for n, _ in _DIAS_PALABRA)
    anios = "|".join(re.escape(n) for n, _ in _ANIOS_PALABRA)
    m = re.search(
        rf"({dias})\s+de\s+({_MESES_ALT})\s+de\s+({anios})",
        p,
    )
    if not m:
        return None
    if _fecha_es_de_titulo(p[max(0, m.start() - 80) : m.start()]):
        return None
    dia = dict(_DIAS_PALABRA)[m.group(1)]
    mes = _MESES_ES.get(m.group(2))
    anio = dict(_ANIOS_PALABRA)[m.group(3)]
    if not mes:
        return None
    f = _fecha(dia, mes, anio)
    if not f:
        return None
    return f, m.group(0)


def extraer_fecha_encabezado(texto: str, *, max_chars: int = 2200) -> Optional[tuple[date, str]]:
    """Fecha de la providencia o del escrito: ciudad + día, en la cabeza."""
    ventana = (texto or "")[:max_chars]
    for m in _RE_CIUDAD_FECHA.finditer(ventana):
        if _fecha_es_de_titulo(ventana[max(0, m.start() - 90) : m.start()]):
            continue
        mes = _MESES_ES.get(_plano(m.group(2)).strip())
        if not mes:
            continue
        f = _fecha(int(m.group(1)), mes, int(m.group(3)))
        if f:
            return f, m.group(0).strip()
    return _fecha_en_palabras(ventana)


def extraer_fecha_presentacion(texto: str) -> Optional[tuple[date, str]]:
    """Fecha de radicación en el acta de reparto (demanda)."""
    m = _RE_PRESENTACION.search((texto or "")[:2500])
    if not m:
        return None
    f = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
    if not f:
        return None
    return f, m.group(0).strip()


def extraer_fecha_reparto(texto: str) -> Optional[tuple[date, str]]:
    """FECHA DE REPARTO / FECHA PRESENTACIÓN / Fecha: 02/oct./2024 del acta."""
    ventana = (texto or "")[:3500]
    m = _RE_REPARTO.search(ventana)
    if m:
        f = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
        if f:
            return f, m.group(0).strip()
    pres = extraer_fecha_presentacion(ventana)
    if pres:
        return pres
    m = re.search(
        r"\b(\d{1,2})/([A-Za-záéíóúñ]{3,12})\.?/(\d{4})\b",
        ventana,
    )
    if m:
        clave = _plano(m.group(2)).strip()[:3]
        mes = _MESES_ABREV.get(clave) or _MESES_ES.get(_plano(m.group(2)).strip())
        if mes:
            f = _fecha(int(m.group(1)), mes, int(m.group(3)))
            if f:
                return f, m.group(0).strip()
    m = re.search(
        r"(?i)\bel d[ií]a\s+(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})",
        (texto or "")[:12000],
    )
    if m:
        mes = _MESES_ES.get(_plano(m.group(2)).strip())
        if mes:
            f = _fecha(int(m.group(1)), mes, int(m.group(3)))
            if f:
                return f, m.group(0).strip()
    correo = extraer_fecha_correo((texto or "")[:12000])
    if correo and re.search(r"acuse de registro|se registr[oó]", texto or "", re.I):
        return correo[0], correo[1]
    m = _RE_FECHA_ACTA_ABREV.search(ventana)
    if m:
        clave = _plano(m.group(2)).strip()[:3]
        mes = _MESES_ABREV.get(clave) or _MESES_ES.get(_plano(m.group(2)).strip())
        if mes:
            f = _fecha(int(m.group(1)), mes, int(m.group(3)))
            if f:
                return f, m.group(0).strip()
    return None


_RE_FECHA_NUM_CONST = re.compile(
    r"(?:Bogot[aá](?:\s*,?\s*D\.?\s*C\.?)?|Fecha de publicaci[oó]n)\s*,?\s*"
    r"(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})",
    re.I,
)
_RE_FECHA_PUB_ABREV = re.compile(
    r"Fecha de publicaci[oó]n\s+(\d{1,2})\s+([A-Za-záéíóúñ]{3,})\.?\s+(\d{4})",
    re.I,
)


def extraer_fecha_constancia_publicacion(texto: str) -> Optional[tuple[date, str]]:
    """Constancia digital de estado: «Bogota, D.C., 24-07-2026» o «24 jul 2026»."""
    ventana = (texto or "")[:2500]
    m = _RE_FECHA_NUM_CONST.search(ventana)
    if m:
        f = _fecha(int(m.group(1)), int(m.group(2)), _anio(m.group(3)))
        if f:
            return f, m.group(0).strip()
    m = _RE_FECHA_PUB_ABREV.search(ventana)
    if m:
        clave = _plano(m.group(2)).strip()[:3]
        mes = _MESES_ABREV.get(clave) or _MESES_ES.get(_plano(m.group(2)).strip())
        if mes:
            f = _fecha(int(m.group(1)), mes, int(m.group(3)))
            if f:
                return f, m.group(0).strip()
    return None


def extraer_fecha_en_la_fecha(texto: str) -> Optional[tuple[date, str]]:
    """Informe secretarial: «En la fecha, 29 de noviembre de 2024»."""
    m = _RE_EN_LA_FECHA.search((texto or "")[:2000])
    if not m:
        return None
    mes = _MESES_ES.get(_plano(m.group(2)).strip())
    if not mes:
        return None
    f = _fecha(int(m.group(1)), mes, int(m.group(3)))
    if not f:
        return None
    return f, m.group(0).strip()


def extraer_fecha_firma_digital(
    texto: str, *, solo_cabeza: bool = False
) -> Optional[tuple[date, str]]:
    """Firma digital del escrito. `solo_cabeza` evita pagarés y anexos al final."""
    ventana = (texto or "")[:5000] if solo_cabeza else (texto or "")[-2000:]
    m = _RE_FIRMA_DIGITAL.search(ventana)
    if not m:
        return None
    f = _fecha(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    if not f:
        return None
    return f, m.group(0).strip()[:200]


def _outlook_desde_juzgado(texto: str) -> bool:
    bloque = _bloque_outlook((texto or "")[:3500], "Desde|De|From", 2)
    return bool(_RE_MAIL_JUZGADO.search(bloque))


def _outlook_para_juzgado(texto: str) -> bool:
    bloque = _bloque_outlook((texto or "")[:3500], "Para|To", 4)
    return bool(_RE_MAIL_JUZGADO.search(bloque))


def fuente_fecha_correo(nombre_pdf: str, texto: str, tipo: str = "") -> str:
    """Remisión al juzgado vs envío a contraparte o entidad oficiada."""
    if es_remision_notificacion_parte(nombre_pdf, texto):
        return FUENTE_REMISION
    para_juzgado = _outlook_para_juzgado(texto)
    desde_juzgado = _outlook_desde_juzgado(texto)
    if desde_juzgado and not para_juzgado:
        return FUENTE_ENVIO_CONTRAPARTE
    if para_juzgado:
        return FUENTE_REMISION
    if (tipo or "").strip().upper() == MEMORIAL:
        return FUENTE_REMISION
    return FUENTE_CORREO


def _oficio_con_firma_juzgado(texto: str) -> bool:
    t = texto or ""
    if not _RE_GENERADO.search(t):
        return False
    if _RE_FIRMA_BLOQUE.search(t):
        return True
    plano = _plano(t[:2000])
    return "rama judicial" in plano or "juzgado" in plano[:500]


def _hit(fecha: date, fuente: str, frag: str, metodo: str) -> IdentificacionFecha:
    return IdentificacionFecha(fecha, fuente, (frag or "")[:400], metodo)


def _sin_providencia_citada(texto: str) -> str:
    """El memorial que adjunta el auto atacado se fecha por el escrito, no por el auto."""
    m = re.search(r"(?im)\n\s*rep[uú]blica de colombia\b", texto or "")
    if m and m.start() > 400:
        return (texto or "")[: m.start()]
    return texto or ""


def _fecha_sello_correo(texto: str) -> Optional[tuple[date, str]]:
    """«25 de julio de 2026 a las 18:26»: el envío del escrito, no un hecho narrado."""
    m = re.search(
        r"(\d{1,2})\s+de\s+([A-Za-záéíóúñ]+)\s+de\s+(\d{4})\s+a\s+las\s+\d{1,2}:\d{2}",
        (texto or "")[:8000],
        re.IGNORECASE,
    )
    if not m:
        return None
    mes = _MESES_ES.get(_plano(m.group(2)).strip())
    if not mes:
        return None
    f = _fecha(int(m.group(1)), mes, int(m.group(3)))
    if not f:
        return None
    return f, m.group(0).strip()


def identificar_fecha_actuacion(
    tipo_documento: str,
    texto: str,
    *,
    nombre_pdf: str = "",
    fecha_reparto: Optional[date] = None,
    fragmento_reparto: str = "",
) -> IdentificacionFecha:
    """Aplica la regla de fecha según el tipo de documento y el canal de envío."""
    tipo = (tipo_documento or "").strip().upper()
    if not tipo and nombre_pdf:
        tipo = identificar_documento(nombre_pdf, texto or "").tipo
    t = texto or ""

    if es_testigo_notificacion_parte(nombre_pdf, t):
        envio = extraer_fecha_envio_contraparte(t)
        if envio:
            fecha, frag, metodo = envio
            return _hit(fecha, FUENTE_ENVIO_CONTRAPARTE, frag, metodo)
        return IdentificacionFecha(None, FUENTE_VACIO, "", FUENTE_VACIO)

    usar_firma = tipo in TIPOS_FIRMA_ELECTRONICA or (
        tipo == OFICIO and _oficio_con_firma_juzgado(t)
    )
    if usar_firma:
        hit = extraer_fecha_firma_electronica(t)
        if hit:
            fecha, frag = hit
            return _hit(fecha, FUENTE_FIRMA, frag, FUENTE_FIRMA)
        enc = extraer_fecha_encabezado(t)
        if enc:
            fecha, frag = enc
            return _hit(fecha, FUENTE_ENCABEZADO, frag, FUENTE_ENCABEZADO)
        if tipo == CONSTANCIA:
            en_f = extraer_fecha_en_la_fecha(t)
            if en_f:
                fecha, frag = en_f
                return _hit(fecha, FUENTE_ENCABEZADO, frag, "en_la_fecha")
            pub = extraer_fecha_constancia_publicacion(t)
            if pub:
                fecha, frag = pub
                return _hit(fecha, FUENTE_ENCABEZADO, frag, "publicacion_estado")
            correo_c = extraer_fecha_correo(t)
            if correo_c:
                fecha, frag, metodo = correo_c
                return _hit(fecha, fuente_fecha_correo(nombre_pdf, t, tipo), frag, metodo)
        if tipo in TIPOS_FIRMA_ELECTRONICA:
            return IdentificacionFecha(None, FUENTE_VACIO, "", FUENTE_VACIO)

    base = _sin_providencia_citada(t) if tipo == MEMORIAL else t
    correo = extraer_fecha_correo(base)
    if correo:
        fecha, frag, metodo = correo
        return _hit(fecha, fuente_fecha_correo(nombre_pdf, t, tipo), frag, metodo)
    if tipo == MEMORIAL:
        sello = _fecha_sello_correo(base)
        if sello:
            fecha, frag = sello
            return _hit(fecha, FUENTE_REMISION, frag, "sello_correo")

    if tipo in {DEMANDA, REFORMA}:
        candidata: Optional[tuple[date, str, str]] = None
        pres = extraer_fecha_presentacion(t)
        if pres:
            candidata = (pres[0], pres[1], "presentacion")
        if candidata is None:
            firma_d = extraer_fecha_firma_digital(t, solo_cabeza=True)
            if firma_d:
                candidata = (firma_d[0], firma_d[1], FUENTE_FIRMA_DIGITAL)
        if candidata is None:
            enc = extraer_fecha_encabezado(t, max_chars=1800)
            if enc:
                candidata = (enc[0], enc[1], FUENTE_ENCABEZADO)
        if fecha_reparto and (candidata is None or candidata[0] < fecha_reparto):
            return _hit(
                fecha_reparto,
                FUENTE_ENCABEZADO,
                fragmento_reparto or "acta de reparto",
                "reparto",
            )
        if candidata:
            fecha, frag, metodo = candidata
            return _hit(fecha, FUENTE_ENCABEZADO, frag, metodo)
        return IdentificacionFecha(None, FUENTE_VACIO, "", FUENTE_VACIO)

    firma_d = extraer_fecha_firma_digital(base)
    if firma_d:
        fecha, frag = firma_d
        return _hit(fecha, FUENTE_FIRMA_DIGITAL, frag, FUENTE_FIRMA_DIGITAL)

    enc = extraer_fecha_encabezado(base, max_chars=1800)
    if enc:
        fecha, frag = enc
        return _hit(fecha, FUENTE_ENCABEZADO, frag, FUENTE_ENCABEZADO)

    if (
        tipo == MEMORIAL
        and fecha_reparto
        and "pretensiones" in _plano(t[:12000])
        and "medidas cautelares" in _plano(t[:12000])
    ):
        return _hit(
            fecha_reparto,
            FUENTE_ENCABEZADO,
            fragmento_reparto or "acta de reparto",
            "reparto",
        )

    return IdentificacionFecha(None, FUENTE_VACIO, "", FUENTE_VACIO)


def _cli(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Identifica svp.actuaciones.fecha_actuacion a partir del texto."
    )
    parser.add_argument("--tipo", default="", help="AUTO, SENTENCIA, OFICIO, MEMORIAL, …")
    parser.add_argument("--file", type=Path, help="Markdown o texto del documento")
    parser.add_argument("--texto", default="", help="Texto directo (si no hay --file)")
    args = parser.parse_args(argv)
    texto = args.texto
    nombre = ""
    if args.file:
        texto = args.file.read_text(encoding="utf-8", errors="replace")
        nombre = args.file.name
    if not texto.strip():
        parser.error("Pase --file o --texto")
    tipo = args.tipo or identificar_documento(nombre, texto).tipo
    ident = identificar_fecha_actuacion(tipo, texto, nombre_pdf=nombre)
    print(f"tipo={tipo} fecha={ident.iso()} fuente={ident.fuente} metodo={ident.metodo}")
    if ident.fragmento:
        print(ident.fragmento.replace("\n", " ")[:240])
    return 0 if ident.fecha else 1


if __name__ == "__main__":
    sys.exit(_cli())
