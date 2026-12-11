"""Paso 2: tipo de documento por el nombre del PDF y por el texto."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

AUTO = "AUTO"
CONSTANCIA = "CONSTANCIA SECRETARIAL"
OFICIO = "OFICIO"
SENTENCIA = "SENTENCIA"
MEMORIAL = "MEMORIAL"
DEMANDA = "DEMANDA"
REFORMA = "REFORMA A LA DEMANDA"
PODER = "PODER"
PAGARE = "PAGARE"
ANEXO = "ANEXO"
ACTA = "ACTA"
CORREO = "CORREO"
CERTIFICADO = "CERTIFICADO"
NO = "no"

TIPOS_SVP = {AUTO, CONSTANCIA, OFICIO, SENTENCIA, MEMORIAL, DEMANDA, REFORMA}

# svp.tipos_documentos
TIPOS_ID = {
    AUTO: 1,
    CONSTANCIA: 2,
    OFICIO: 3,
    SENTENCIA: 4,
    MEMORIAL: 5,
    DEMANDA: 6,
    REFORMA: 7,
}


@dataclass(frozen=True)
class IdentificacionDocumento:
    tipo: str
    por_nombre: str
    por_regex: str


def _plano(texto: str) -> str:
    base = unicodedata.normalize("NFD", texto or "")
    sin_tilde = "".join(c for c in base if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", sin_tilde.lower()).strip()


def _stem(nombre_pdf: str) -> str:
    nombre = nombre_pdf.replace("\\", "/").split("/")[-1]
    if nombre.lower().endswith(".pdf"):
        nombre = nombre[:-4]
    nombre = re.sub(r"([a-záéíóúñ])([A-ZÁÉÍÓÚÑ])", r"\1 \2", nombre)
    nombre = re.sub(r"([A-Za-z])(\d)", r"\1 \2", nombre)
    nombre = re.sub(r"(\d)([A-Za-z])", r"\1 \2", nombre)
    return nombre


_RE_UUID_NOMBRE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.I,
)


def _nombre_es_uuid(nombre_pdf: str) -> bool:
    return bool(_RE_UUID_NOMBRE.match(_stem(nombre_pdf).strip()))


def tipo_por_nombre(nombre_pdf: str) -> str:
    """Tipo que se lee en el nombre del archivo. 'no' si el nombre no alcanza."""
    if _nombre_es_uuid(nombre_pdf):
        return NO
    nombre = _plano(_stem(nombre_pdf))
    if not nombre:
        return NO
    if "sustitucion" in nombre and "poder" in nombre:
        return MEMORIAL
    if "poder" in nombre and "memorial" not in nombre:
        return PODER
    if "pagare" in nombre or re.search(r"\btitulo\b", nombre):
        return PAGARE
    if "sentencia" in nombre:
        return SENTENCIA
    if re.search(r"\b(?:constancia|contancia)\b", nombre) or re.search(
        r"informe\s+entrada", nombre
    ):
        return CONSTANCIA
    if "mandamiento" in nombre or re.search(r"\bauto\b", nombre):
        return AUTO
    if re.search(r"\btestigo\b", nombre):
        return MEMORIAL
    if re.search(r"aport[ao].*constancia|constancia.{0,20}notific", nombre) and "secretar" not in nombre:
        return MEMORIAL
    if re.search(r"aport[ao]", nombre) and any(
        p in nombre for p in ("soporte", "retencion", "salarial", "deposito", "embargo")
    ):
        return MEMORIAL
    if "soporte" in nombre and any(p in nombre for p in ("envio", "notificacion", "correo")):
        return MEMORIAL
    if "respuesta" in nombre and (
        "oficio" in nombre or "ofno" in nombre or re.search(r"of\s*n", nombre)
    ):
        return OFICIO
    if "solicitud" in nombre and "oficio" in nombre:
        return MEMORIAL
    if "constancia" in nombre and "auto" not in nombre:
        return CONSTANCIA
    if any(p in nombre for p in ("correo", "recibido", "outlook")) or re.search(
        r"(^| )rta( |$)", nombre
    ):
        return CORREO
    if re.search(r"\boficio\b", nombre) or re.search(r"\boficia\b", nombre):
        return OFICIO
    if any(
        p in nombre
        for p in (
            "anexo",
            "afiliacion",
            "formulario",
            "cedula",
            "camara",
            "tarjeta",
            "escritura",
            "rues",
            "extracto",
            "rut ",
        )
    ) or nombre.endswith(" rut") or " certificado existencia" in nombre:
        return ANEXO
    if any(
        p in nombre
        for p in (
            "memorial",
            "impulso",
            "subsanacion",
            "subsana",
            "apelacion",
            "reposicion",
            "descorre",
            "nulidad",
        )
    ):
        return MEMORIAL
    if "solicitud" in nombre and any(
        p in nombre for p in ("medida", "cautelar", "impulso", "subsana", "decreto", "memorial")
    ):
        return MEMORIAL
    if "medida" in nombre and "cautelar" in nombre:
        return MEMORIAL
    if "liquidacion" in nombre and "auto" not in nombre:
        return MEMORIAL
    if ("constancia" in nombre or re.search(r"\binforme\b", nombre)) and "secretar" in nombre:
        return CONSTANCIA
    if "constancia" in nombre or re.search(r"\binforme secretar", nombre):
        return CONSTANCIA
    if "reforma" in nombre and "demanda" in nombre:
        return REFORMA
    if re.search(r"\bdemanda\b", nombre) or "escrito demanda" in nombre:
        return DEMANDA
    if any(p in nombre for p in ("acta", "reparto", "secuencia")):
        return ACTA
    if "certificado" in nombre:
        return CERTIFICADO
    return NO


def es_testigo_notificacion_parte(nombre_pdf: str, texto: str) -> bool:
    """Testigo de Litigio Virtual: anexo del memorial que aporta la notificación personal.

    Plantilla: Enviar_notificacion_personal_Litigio_Virtual
    (Certificado de Notificación Electrónica + cuerpo 'Se notifica el auto admisorio').
    Lo envía la parte, así que es MEMORIAL, no certificado ni correo suelto.
    """
    n = _plano(_stem(nombre_pdf))
    if re.search(r"\btestigo(?:\s*\d+)?\b", n):
        return True
    p = _plano(texto or "")[:5000]
    if "litigiovirtual" not in p and "litigio virtual" not in p:
        return False
    return bool(
        "certificado de notificacion electronica" in p
        or re.search(r"certifica que ha prestado el servicio de envio", p)
        or ("correo certificado" in p and "se notifica el auto admisorio" in p)
    )


def es_remision_notificacion_parte(nombre_pdf: str, texto: str) -> bool:
    """Correo al juzgado que adjunta el testigo (mismo flujo Litigio Virtual)."""
    n = _plano(_stem(nombre_pdf))
    if re.search(r"remision.{0,24}(?:soporte|testigo).{0,24}notific", n):
        return True
    if "soporte" in n and "notific" in n:
        return True
    p = _plano(texto or "")[:4000]
    if re.search(r"se adjunta el testigo.{0,120}(?:litigio virtual|correo certificado)", p):
        return True
    if re.search(r"nos permitimos informar.{0,100}notificaci", p) and "testigo" in p:
        return True
    return False


def _escrito_pide_nulidad(texto: str) -> bool:
    """El escrito de la parte pide nulidad. El auto que cita después no cambia el tipo."""
    corte = re.search(
        r"(?i)\n\s*rep[uú]blica de colombia\b|\bRESUELVE\b",
        texto or "",
    )
    fin = corte.start() if corte and corte.start() > 180 else 1800
    cabeza = _plano((texto or "")[:fin])
    return bool(
        re.search(
            r"solicitud de nulidad|solicito la nulidad|nulidad de (?:las )?actuaciones",
            cabeza,
        )
    )


def tipo_por_regex(texto: str, nombre_pdf: str = "") -> str:
    """Tipo que se lee en el markdown. 'no' si no hay una marca clara."""
    plano = _plano(texto)
    if len(re.sub(r"[^a-z0-9]", "", plano)) < 40:
        return NO
    if es_testigo_notificacion_parte(nombre_pdf, texto) or es_remision_notificacion_parte(
        nombre_pdf, texto
    ):
        return MEMORIAL
    cabeza = plano[:2500]
    if _es_correo(cabeza):
        interno = _tipo_dentro_correo(cabeza, plano)
        if interno != NO:
            return interno
        if es_remision_al_juzgado(texto):
            return MEMORIAL
        return CORREO
    if _escrito_pide_nulidad(texto):
        return MEMORIAL
    if _es_oficio(cabeza, plano):
        return OFICIO
    if _es_auto(cabeza, plano):
        return AUTO
    if _es_sentencia(cabeza):
        return SENTENCIA
    if _es_demanda(plano):
        return DEMANDA
    if "acta individual de reparto" in cabeza or "acta de reparto" in cabeza:
        return ACTA
    if "pagare" in cabeza and ("carta de instrucciones" in cabeza or "pagare n" in cabeza or "pagare y carta" in cabeza):
        return PAGARE
    if any(
        marca in cabeza
        for marca in (
            "certificado de existencia",
            "certificado de vigencia",
            "registro nacional de abogados",
            "copia de la cedula",
            "copia de cedula",
        )
    ):
        return CERTIFICADO
    if "formulario de conocimiento" in cabeza:
        return ANEXO
    if "informe secretarial" in cabeza or "constancia secretarial" in cabeza:
        return CONSTANCIA
    if _es_memorial(cabeza, plano):
        return MEMORIAL
    return NO


def cuerpo_sobre_outlook(texto: str, *, max_chars: int = 2500) -> str:
    """Cuerpo del correo Outlook, sin el PDF adjunto ni el oficio citado.

    Varios mensajes en el mismo PDF (p. ej. dos inscripciones) se concatenan.
    """
    t = texto or ""
    plano_cabeza = _plano(t[:1200])
    if "outlook" not in plano_cabeza and not re.search(
        r"(?:^|\n)\s*(?:desde|de|from)\s*[:\-].{0,80}@", t[:800], re.I
    ):
        return t[:max_chars]
    bloques = re.split(r"(?=(?:^|\n)Outlook\s*$)", t, flags=re.MULTILINE)
    if len(bloques) <= 1:
        bloques = [t]
    cuerpos: list[str] = []
    for bloque in bloques:
        b = bloque.strip()
        if len(b) < 40:
            continue
        pb = _plano(b[:900])
        if re.search(r"\boficio\s*n", pb) and (
            "rama judicial" in pb or "juzgado cuarenta" in pb or "juzgado 0" in pb
        ):
            continue
        corte = re.search(
            r"\nFirmado Por:|"
            r"\nREPÚBLICA DE COLOMBIA|"
            r"\nEste documento fue generado",
            b,
            re.I,
        )
        trozo = b[: corte.start()] if corte else b[:1800]
        cuerpos.append(trozo.strip())
    if not cuerpos:
        return t[:max_chars]
    return "\n\n".join(cuerpos)[:max_chars]


def _es_correo(cabeza: str) -> bool:
    if "outlook" in cabeza or "bandeja de entrada" in cabeza:
        return True
    if "certificado de notificacion electronica" in cabeza:
        return True
    if "enviado el" in cabeza and "asunto" in cabeza:
        return True
    if "soporte de envio de correo" in cabeza or "notificacion compartido externo" in cabeza:
        return True
    if re.search(r"\b(?:desde|de|from)\s+.{0,80}@", cabeza) and "asunto" in cabeza:
        return True
    return False


_RE_MAIL_JUZGADO = re.compile(
    r"@(?:[a-z0-9.-]+\.)?(?:cendoj\.)?ramajudicial\.gov\.co|@notificacionesrj\.gov\.co",
    re.I,
)


def _bloque_outlook(texto: str, campo: str, lineas: int = 4) -> str:
    m = re.search(rf"(?:^|\n)\s*(?:{campo})\s*:?\s*", texto or "", re.I)
    if not m:
        return ""
    return "\n".join((texto or "")[m.end() :].splitlines()[:lineas])


def es_remision_al_juzgado(texto: str) -> bool:
    """Outlook desde un tercero o parte hacia un correo de la Rama."""
    cabeza = (texto or "")[:3500]
    desde = _bloque_outlook(cabeza, "Desde|De|From", 2)
    para = _bloque_outlook(cabeza, "Para|To", 4)
    if not _RE_MAIL_JUZGADO.search(para):
        return False
    return not _RE_MAIL_JUZGADO.search(desde)


def es_envio_desde_juzgado(texto: str) -> bool:
    cabeza = (texto or "")[:3500]
    desde = _bloque_outlook(cabeza, "Desde|De|From", 2)
    para = _bloque_outlook(cabeza, "Para|To", 4)
    return bool(_RE_MAIL_JUZGADO.search(desde) and not _RE_MAIL_JUZGADO.search(para))


def _tipo_dentro_correo(cabeza: str, plano: str) -> str:
    """El PDF es un sobre de Outlook: el acto es el escrito interno, no el correo."""
    if re.search(
        r"se realiz[oó] la notificaci|se adjunta el testigo|nos permitimos informar que se realiz|"
        r"remision soporte notificaci|allega.{0,40}constancia",
        cabeza,
    ):
        return MEMORIAL
    if any(
        x in cabeza
        for x in (
            "subsanacion",
            "impulso procesal",
            "sustitucion de poder",
            "memorial de",
            "interpongo",
            "descorre",
        )
    ):
        return MEMORIAL
    if _es_memorial(cabeza, plano):
        return MEMORIAL
    if _es_demanda(plano):
        return DEMANDA
    if "soporte notificacion" in cabeza or "testigo" in cabeza:
        return MEMORIAL
    if _marcas_auto_fuertes(plano) or (
        "resuelve" in plano[:12000] and "juzgado" in cabeza and not _vocativo_parte(cabeza[:400])
    ):
        return AUTO
    return NO


def _es_oficio(cabeza: str, plano: str = "") -> bool:
    if re.search(r"\boficio(?:\s+civil)?\s*n", cabeza) or cabeza.startswith("oficio "):
        return True
    if re.search(r"de la manera mas atenta.{0,80}comunicar", cabeza) and "juzgado" in cabeza[:800]:
        return True
    if re.search(r"me permito comunicar|me dirijo para comunicar", cabeza) and "juzgado" in cabeza[:900]:
        return True
    return bool(re.search(r"\boficio(?:\s+civil)?\s*n", (plano or "")[:4000]))


def _es_sentencia(cabeza: str) -> bool:
    if "sentencia" in cabeza[:800] and "juzgado" in cabeza[:1200]:
        return True
    return False


_RE_DESPACHO_JUEZ = re.compile(
    r"a despacho de[l]? (la )?(senor a|senora|senor) juez"
)


def _vocativo_parte(texto: str) -> bool:
    """Dirige el escrito al juez la parte, no la secretaría ('a despacho del señor juez')."""
    limpio = _RE_DESPACHO_JUEZ.sub(" ", texto or "")
    return bool(
        re.search(
            r"senor(?:a|es)?(?:\s+a)?\s+juez|senores?\s+juzgado|honorables?\s+juzgado",
            limpio,
        )
    )


def _marcas_auto_fuertes(plano: str) -> bool:
    """Providencia del juzgado: no depende del nombre del PDF ni de una cabeza corta."""
    ventana = plano[:25000]
    if "auto interlocutorio" in ventana or "auto de sustanciacion" in ventana:
        return True
    if re.search(r"providencia\s+auto", ventana):
        return True
    if re.search(r"\bauto n\b", ventana):
        return True
    if "notifiquese y cumplase" in ventana and "juzgado" in ventana:
        return True
    if re.search(r"decision\s+(inadmite|rechaza|niega|libra|admite|decreta)", ventana):
        return True
    if "en merito de lo expuesto" in ventana and "resuelve" in ventana:
        return True
    return False


def _es_auto(cabeza: str, plano: str) -> bool:
    if "acta individual de reparto" in cabeza[:400] or "acta de reparto" in cabeza[:400]:
        return False
    if re.search(r"remision soporte notificaci|se adjunta el testigo", cabeza[:800]):
        return False
    if _marcas_auto_fuertes(plano):
        return True
    if _vocativo_parte(cabeza) and "pretensiones" in plano[:16000]:
        return False
    if "constancia secretarial" in cabeza[:120] and "ingresa" in cabeza[:220]:
        return True
    if "interlocutorio" in cabeza:
        return True
    if "juzgado" in cabeza and not _vocativo_parte(cabeza[:500]):
        if "inadmite" in cabeza or re.search(r"\bdecreta(r)?\b", cabeza):
            return True
    if re.search(r"\bauto n", cabeza):
        return True
    if "mandamiento de pago" in cabeza and "juzgado" in cabeza and not _vocativo_parte(cabeza[:500]):
        return True
    if "librar mandamiento" in plano[:12000] and "juzgado" in cabeza:
        if not _vocativo_parte(cabeza[:350]):
            return True
    if (
        ("resuelve" in plano[:16000] or "decision" in plano[:16000])
        and "juzgado" in cabeza
        and "pretensiones" not in cabeza[:700]
        and not _vocativo_parte(cabeza[:400])
    ):
        return True
    return False


def _es_memorial(cabeza: str, plano: str = "") -> bool:
    if "medidas cautelares" in cabeza[:900]:
        return True
    if "solicitud decreto medidas" in cabeza or "solicitud de medidas" in cabeza:
        return True
    if "impulso procesal" in cabeza:
        return True
    if "sustitucion de poder" in cabeza or "memorial de sustitucion" in cabeza:
        return True
    if re.search(r"\bsubsan(?:o|amos|ar|acion)\b", cabeza):
        return True
    if re.search(r"interpong[oa]s?.{0,40}recurso", cabeza):
        return True
    if _vocativo_parte(cabeza) and re.search(
        r"\b(?:peticiones|solicito|comedidamente|allega|me permito radicar)\b",
        cabeza,
    ):
        if "pretensiones" not in (plano or cabeza)[:8000]:
            return True
    return False


def _es_demanda(plano: str) -> bool:
    ventana = plano[:16000]
    if "cuaderno medida" in ventana[:600]:
        return False
    if _marcas_auto_fuertes(plano):
        return False
    if not _vocativo_parte(ventana):
        return False
    if "pretensiones" in ventana:
        return True
    if "referencia demanda" in ventana[:4000] or "demanda ejecutiva" in ventana[:2500]:
        return True
    return False


def _pista_carpeta(ruta: str) -> str:
    r = _plano(ruta or "")
    if "medida" in r:
        return "medida"
    if "principal" in r:
        return "principal"
    return ""


def identificar_documento(
    nombre_pdf: str, texto: str, ruta: str = ""
) -> IdentificacionDocumento:
    por_nombre = tipo_por_nombre(nombre_pdf)
    por_regex = tipo_por_regex(texto, nombre_pdf)
    tipo = _decidir(por_nombre, por_regex)
    if tipo == CONSTANCIA and _cuerpo_es_oficio(texto):
        tipo = OFICIO
    elif tipo == CONSTANCIA and es_remision_al_juzgado(texto):
        tipo = MEMORIAL
    tipo = _ajustar_por_carpeta(tipo, por_regex, ruta, texto)
    return IdentificacionDocumento(
        tipo=tipo,
        por_nombre=por_nombre,
        por_regex=por_regex,
    )


def _ajustar_por_carpeta(tipo: str, por_regex: str, ruta: str, texto: str) -> str:
    """UUID u otros nombres opacos: la carpeta del expediente ayuda."""
    pista = _pista_carpeta(ruta)
    if not pista:
        return tipo
    if pista == "medida" and tipo in {ANEXO, NO, CERTIFICADO, ACTA, CORREO}:
        if por_regex in TIPOS_SVP:
            return por_regex
        plano = _plano(texto)
        cabeza = plano[:2500]
        if _es_auto(cabeza, plano):
            return AUTO
        if _es_oficio(cabeza, plano):
            return OFICIO
        if _es_memorial(cabeza, plano) or _vocativo_parte(cabeza):
            return MEMORIAL
    if pista == "principal" and tipo in {ANEXO, NO} and por_regex in TIPOS_SVP:
        return por_regex
    return tipo


def _cuerpo_es_oficio(texto: str) -> bool:
    """El archivo se llama constancia, pero el cuerpo es el oficio del juzgado."""
    cabeza = (texto or "")[:1200]
    if re.search(
        r"outlook|elementos enviados|bandeja de entrada|me permito remitir",
        cabeza,
        re.I,
    ):
        return False
    return bool(
        re.search(r"oficio\s*(?:n[o°.]|no\b|civil)", cabeza, re.I)
        and re.search(r"juzgado", cabeza, re.I)
    )


def _decidir(por_nombre: str, por_regex: str) -> str:
    if por_nombre == por_regex and por_nombre != NO:
        return por_nombre
    if por_nombre == MEMORIAL:
        return MEMORIAL
    if por_nombre == CONSTANCIA and por_regex == MEMORIAL:
        return CONSTANCIA
    if por_regex == MEMORIAL and por_nombre in {NO, CORREO, ACTA, CERTIFICADO, ANEXO}:
        return MEMORIAL
    if por_nombre == CONSTANCIA and por_regex == CORREO:
        return CONSTANCIA
    if por_nombre == CORREO and por_regex not in {MEMORIAL, DEMANDA, AUTO, OFICIO}:
        return CORREO
    if por_regex == CORREO and por_nombre in {NO, ACTA, CERTIFICADO}:
        return CORREO
    if por_nombre == OFICIO:
        return OFICIO
    if por_regex == AUTO and por_nombre in {DEMANDA, REFORMA, NO, ANEXO, PAGARE, ACTA}:
        return AUTO
    if por_nombre == DEMANDA and por_regex in {NO, ACTA, DEMANDA, ANEXO, CORREO, PAGARE}:
        return DEMANDA
    if por_nombre == AUTO and por_regex in {NO, AUTO, CONSTANCIA, OFICIO, PAGARE}:
        return AUTO
    if por_nombre in TIPOS_SVP:
        return por_nombre
    if por_regex in TIPOS_SVP:
        return por_regex
    if por_nombre == ANEXO or por_regex == ANEXO:
        return ANEXO
    if por_regex != NO:
        return por_regex
    if por_nombre != NO:
        return por_nombre
    return ANEXO
