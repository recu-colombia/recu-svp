"""Paso: verbo de la frase SVP, según el tipo de documento.

Catálogo: svp.relacion_documento_verbo + svp.tipos_verbos (el usuario lo
mencionó como relacion_sujeto_documento; esa tabla solo une sujeto↔documento).

Reglas:
- DEMANDA y REFORMA A LA DEMANDA: un solo verbo, PRETENDE.
- AUTO y SENTENCIA: acápite RESUELVE, DECISIÓN o DECRETA; un verbo por numeral.
- MEMORIAL: acápite PRETENDE / PETICIÓN / PETICIONES; un verbo por numeral.
- CONSTANCIA SECRETARIAL y OFICIO: sin acápite; regex en el cuerpo y, si
  no hay match, LLM.
- ANEXO: no hay frase propia.

Regex propone candidatos. El LLM (DeepSeek Flash) solo entra si algún
numeral con acto quedó sin verbo. No se inventan verbos fuera del
catálogo. Si el LLM falla, se usan los hits regex.

ORDENA y PRETENDE suelen llevar un infinitivo en el complemento
(ORDENA notificar…; PRETENDE librar…). Ese infinitivo no es otro verbo SVP.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from app.clasificador.grammar_helpers import recortar_en_limite
from app.clasificador.identificar_documento import (
    ANEXO,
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
    _escrito_pide_nulidad,
    _plano,
)
from app.clasificador.svp_comun import (
    buscar_md as _buscar_md,
    close_engine,
    ollama_cfg as _ollama_cfg,
    take_engine,
    texto_doc as _texto_doc,
)

FUENTE_FIJO = "fijo"
FUENTE_REGEX = "regex"
FUENTE_LLM = "llm"
FUENTE_SINONIMO = "sinonimo"
FUENTE_VACIO = "vacio"

# Dump 2026-03-19 + verbos que ya aparecen en muestras_manuales.
_VERBOS_NOMBRE: dict[int, str] = {
    7: "ACCEDE",
    8: "APRUEBA",
    9: "CONCEDE",
    10: "CONFIRMA",
    11: "CORRE",
    12: "DECRETA",
    13: "FIJA",
    14: "INADMITE",
    15: "LIBRA",
    16: "MODIFICA",
    17: "NIEGA",
    18: "ORDENA",
    19: "RECHAZA",
    20: "REVOCA",
    21: "ADMITE",
    22: "INCIDENTE",
    23: "REQUIERE",
    24: "PRETENDE",
    25: "COTEJA",
    26: "DEVUELVE",
    27: "EXPIDE",
    28: "HACE",
    29: "INCLUYE",
    30: "VERIFICA",
    31: "NOTIFICA",
    32: "PRACTICA",
    33: "RESPONDE",
    34: "LEVANTA",
    35: "DESCORRE",
    36: "RADICA",
    37: "APORTA",
    38: "SUBSANA",
    39: "SOLICITA",
    40: "INTERPONE",
    41: "CUMPLE",
    42: "PRORROGA",
    43: "TERMINA",
    44: "CONDENA",
    45: "LIQUIDA",
    46: "RECONOCE",
    47: "ARCHIVA",
}

_CATALOGO_TIPO_IDS: dict[str, tuple[int, ...]] = {
    AUTO: (7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 34, 42, 43, 46, 47),
    CONSTANCIA: (11, 13, 25, 26, 27, 28, 29, 30, 31, 32, 41, 45, 47),
    OFICIO: (18, 31, 32, 33, 34, 35, 36, 41),
    SENTENCIA: (7, 10, 12, 16, 17, 18, 19, 20, 43, 44, 47),
    MEMORIAL: (31, 33, 35, 36, 37, 38, 39, 40, 41),
    DEMANDA: (24,),
    REFORMA: (24,),
}

_IRREGULARES: dict[str, tuple[str, ...]] = {
    "libra": ("librar", "librando", "librese", "libranse"),
    "reconoce": ("reconocer", "reconozcase", "reconozcanse", "reconociendo"),
    "ordena": ("ordenar", "ordenese", "ordenanse", "ordene", "ordenando", "ordeno"),
    "decreta": ("decretar", "decretese", "decretanse", "decrete", "decretando"),
    "niega": ("negar", "negando", "niegase", "nieganse", "nieguese", "deniegase", "denegar", "deniega"),
    "aprueba": ("aprobar", "apruebese", "aprobarse", "aprobando"),
    "requiere": ("requerir", "requierase", "requieranse", "requiera", "requerirse"),
    "notifica": ("notificando",),
    "condena": ("condenar", "condenese", "condene", "condenando"),
    "liquida": ("liquidar", "liquidese", "liquide", "liquidando", "liquidacion"),
    "prorroga": ("prorrogar", "prorroguese", "prorrogue", "prorrogando"),
    "termina": ("terminar", "terminese", "terminado", "terminada"),
    "archiva": ("archivar", "archivese", "archivense", "archive"),
    "levanta": ("levantar", "levantese", "levantense", "levante", "levantamiento"),
    "solicita": ("solicitar", "solicito", "solicitamos", "sirvase", "sirvanse", "ruego", "ruega"),
    "cumple": ("cumplir", "cumplio", "cumplido", "cumplimiento"),
    "pretende": ("pretender", "pretendo"),
    "accede": ("acceder", "accedase"),
    "concede": ("conceder", "concedase"),
    "confirma": ("confirmar", "confirmese"),
    "modifica": ("modificar", "modifiquese"),
    "rechaza": ("rechazar", "rechacese"),
    "revoca": ("revocar", "revoquese"),
    "admite": ("admitir", "admitase", "admitanse"),
    "inadmite": ("inadmitir", "inadmitase", "inadmitanse"),
    "fija": ("fijar", "fijese", "fijense"),
    "practica": ("practicar", "practiquese", "practique"),
    "responde": ("responder", "respondase"),
    "aporta": ("aportar", "aportamos", "aporto"),
    "subsana": ("subsanar", "subsano", "subsanamos"),
    "interpone": ("interponer", "interpongo", "interponemos"),
    "radica": ("radicar", "radico", "radicamos"),
    "descorre": ("descorrer", "descorrase"),
    "expide": ("expedir", "expidase"),
    "devuelve": ("devolver", "devuelvase"),
    "coteja": ("cotejar", "cotejese"),
    "verifica": ("verificar", "verifiquese"),
    "incluye": ("incluir", "incluyase"),
    "hace": ("hace constar", "hace saber", "hagase constar"),
    "corre": ("correr", "corrase", "correse", "corrase traslado", "se da traslado"),
    "incidente": ("dar tramite al incidente", "abrir incidente", "abre incidente"),
}

_FRASES: tuple[tuple[str, str], ...] = (
    (r"\bda(?:r|se)?\s+por\s+terminad[oa]s?\b", "TERMINA"),
    (r"\bse\s+da\s+por\s+terminad[oa]s?\b", "TERMINA"),
    (r"\bdeclarar?\s+terminad[oa]s?\b", "TERMINA"),
    (r"\bterminaci[oó]n\s+del\s+proceso\b", "TERMINA"),
    (r"\bdeclarar?\s+terminad[oa].{0,40}desistimiento", "TERMINA"),
    (r"\bdecret(?:ar|a|ese)\s+la\s+terminaci[oó]n\b", "TERMINA"),
    (r"\bretiro\s+de\s+la\s+demanda\b", "TERMINA"),
    (r"\bse\s+tiene\s+por\s+retirad[oa]\s+la\s+demanda\b", "TERMINA"),
    (r"\bdesistimiento\s+de\s+las\s+pretensiones\b", "TERMINA"),
    (r"\btermin\w.{0,50}(?:transacci[oó]n|conciliaci[oó]n|pago de la obligaci[oó]n)\b", "TERMINA"),
    (r"\barchiv(?:ese|ense)\b", "ARCHIVA"),
    (r"\bse\s+archiva\s+(?:el\s+)?(?:proceso|expediente)\b", "ARCHIVA"),
    (r"\barchivo\s+del\s+expediente\b", "ARCHIVA"),
    (r"\bprocediendo\s+(?:finalmente\s+)?al\s+archivo\b", "ARCHIVA"),
    (r"\bproc[eé]dase\s+(?:al\s+)?archiv", "ARCHIVA"),
    (r"\barchivo\s+definitivo\b", "ARCHIVA"),
    (r"\barchivar\s+(?:el\s+)?(?:proceso|expediente)\b", "ARCHIVA"),
    (r"\blevantamiento\s+de\s+(?:las\s+)?(?:cautelas|medidas|embargo)", "LEVANTA"),
    (r"\bordena(?:r)?\s+el\s+levantamiento\b", "LEVANTA"),
    (r"\blevant(?:ese|ense|ar|a)n?\s+(?:el |la |las )?(?:embargo|medida|cautela)", "LEVANTA"),
    (r"\bdecret(?:ar|a|ese)\s+el\s+levantamiento", "LEVANTA"),
    (r"\bse\s+levantan?\s+(?:las )?(?:cautelas|medidas)", "LEVANTA"),
    (r"\bse\s+procede\s+a\s+realizar\s+la\s+liquidaci[oó]n\b", "LIQUIDA"),
    (r"\bliquidaci[oó]n\s+de\s+(?:costas|cr[eé]dito)", "LIQUIDA"),
    (r"\bliqu[ií]d(?:ese|ense|ar|a)\s+(?:el |la |las )?(?:cr[eé]dito|condena|costas)", "LIQUIDA"),
    (r"\bse\s+niega(?:\s+de\s+plano)?\b", "NIEGA"),
    (r"\babstenerse de reconoc(?:er)?\s+(?:la )?personer", "NIEGA"),
    (r"\bneg(?:ar|ando)\s+(?:de\s+plano\s+)?(?:la |el |las )?(?:totalidad|pretensi|excepci|mandamiento|medida|recurso|demanda)", "NIEGA"),
    (r"\bnieg[aá](?:se|nse)?(?:\s+de\s+plano)?\s+(?:la |el |las )?(?:orden|pretensi|mandamiento|medida|excepci|recurso)", "NIEGA"),
    (r"\bniega(?:\s+de\s+plano)?\s+la\s+orden\s+de\s+ejecuci[oó]n\b", "NIEGA"),
    (r"\bdenieg(?:a|ase|ue)\b", "NIEGA"),
    (r"\bdecret(?:ar|a|ese)\s+(?:el |la |las )?(?:embargo|medida|cautela)", "DECRETA"),
    (r"\breconoc(?:er|e|erse)?\s+(?:la )?(?:personer[ií]a|personer)", "RECONOCE"),
    (r"\brecon[oó]zcase\s+(?:la )?(?:personer[ií]a|personer)", "RECONOCE"),
    (r"\blibrar?\s+mandamiento", "LIBRA"),
    (r"\binadmit(?:ase|anse|ir|e)\b", "INADMITE"),
    (r"\bse\s+inadmite\b", "INADMITE"),
    (r"\brech[aá](?:cese|zar|za)\s*(?:de\s+plano)?", "RECHAZA"),
    (r"\bse\s+rechaza\b", "RECHAZA"),
    (r"\badmit(?:ase|anse|ir|e)\s+(?:la |el )?(?:presente )?(?:demanda|recurso|incidente|reforma)", "ADMITE"),
    (r"\bse\s+admite\s+(?:la )?demanda", "ADMITE"),
    (r"\brequi[eé]r(?:ase|ir|e)\b", "REQUIERE"),
    (r"\bse\s+requiere\s+a\s+(?:la\s+)?parte", "REQUIERE"),
    (r"\bprev[eé]ngase\b", "REQUIERE"),
    (r"\baperc[ií]b(?:ase|ir)\b", "REQUIERE"),
    (r"\bso\s+pena.{0,120}desistimiento", "REQUIERE"),
    (r"\bso\s+pena\s+de\s+(?:terminar|la\s+consecuencia)", "REQUIERE"),
    (r"\bse\s+le\s+concede.{0,120}so\s+pena", "REQUIERE"),
    (r"\bseguir\s+adelante\b", "ORDENA"),
    (r"\bsiga\s+adelante\s+(?:con\s+)?la\s+ejecuci", "ORDENA"),
    (r"\b(?:ordenar|fijar|decretar)\s+(?:el )?aval[uú]o", "ORDENA"),
    (r"\bse[nñ]al(?:ese|ar|a)\s+fecha\s+(?:para\s+)?(?:el )?remate", "ORDENA"),
    (r"\bdesgl[oó]s(?:ese|ar|e)\b", "ORDENA"),
    (r"\bentregar\s+(?:a\s+la\s+parte|los\s+documentos|el\s+t[ií]tulo)", "ORDENA"),
    (r"\borden(?:ar|a|ese)\s+(?:su |la |el )?remisi[oó]n\b", "ORDENA"),
    (r"\bremit(?:ir|ase|a)\s+(?:el |la )?(?:expediente|demanda|proceso|integridad)", "ORDENA"),
    (r"\bl[ií]brese\s+(?:el |los )?(?:oficio|oficios)", "ORDENA"),
    (r"\boficie(?:se)?\b|\boficiar\b", "ORDENA"),
    (r"^(?:notif(?:ique|iquese|icar)\b)", "ORDENA"),
    (r"\baprueb(?:e|ese|ar|a)\s+(?:la |el )?(?:liquidaci|costas|aval[uú]o|remate)", "APRUEBA"),
    (r"\bse\s+aprueba\s+(?:la |el )?(?:liquidaci|aval[uú]o|remate)", "APRUEBA"),
    (r"\bf[ií]j(?:ese|ense|en|ar|a)\s+(?:el |las |la )?(?:agencias|costas|gastos|fecha|audiencia|cauci[oó]n)", "FIJA"),
    (r"\bprest(?:e|ar|ese)\s+cauci[oó]n\b", "FIJA"),
    (r"\bconced(?:ase|er|e)\s+(?:el |la )?(?:recurso|apelaci|reposici|s[uú]plica)", "CONCEDE"),
    (r"\bmodif(?:[ií]quese|icar|ica)\b", "MODIFICA"),
    (r"\brevo(?:quese|car|ca)\b", "REVOCA"),
    (r"\bconfirm(?:ese|ar|a)\b", "CONFIRMA"),
    (r"\bacced(?:er|e|ase)\s+(?:a )?(?:las )?medidas cautelares", "DECRETA"),
    (r"\bacced(?:er|e|ase)\s+(?:a )?(?:las )?(?:pretensi|lo pedido|lo solicitado)", "ACCEDE"),
    (r"\bse\s+accede\b", "ACCEDE"),
    (r"\b(?:dar|dese|d[eé])\s+tr[aá]mite\s+al\s+incidente", "INCIDENTE"),
    (r"\bse\s+abre\s+(?:el )?incidente", "INCIDENTE"),
    (r"\bincidente\s+de\s+(?:desacato|nulidad|liquidaci)", "INCIDENTE"),
    (r"\bprorrog(?:ar|a|uese)\s+(?:el |la |su )?(?:t[eé]rmino|competencia|plazo)", "PRORROGA"),
    (r"\bc[oó]rrese\s+traslado", "CORRE"),
    (r"\bc[oó]rrase\s+traslado", "CORRE"),
    (r"\bse\s+corre\s+traslado", "CORRE"),
    (r"\bcorrer\s+traslado", "CORRE"),
    (r"\bse\s+da\s+traslado", "CORRE"),
    (r"\bconden(?:ar|e|ese|a)\s+(?:en |a )?(?:costas|la parte|al demandad)", "CONDENA"),
    (r"\bse\s+condena\b", "CONDENA"),
    (r"\bdescorre(?:r)?\s+(?:el )?traslado", "DESCORRE"),
    (r"\binterpon(?:go|emos|er)\s+(?:el |la )?(?:recurso|apelaci|reposici|s[uú]plica)", "INTERPONE"),
    (r"\brecurso\s+de\s+(?:apelaci[oó]n|reposici[oó]n|s[uú]plica|queja)", "INTERPONE"),
    (r"\baport(?:o|amos|ar)\s+(?:la )?(?:liquidaci|documentaci|prueba|escrito|soporte|comprobante)", "APORTA"),
    (r"\balleg[oa]\s+(?:la )?(?:liquidaci|documentaci)", "APORTA"),
    (r"\benvi[oó]\s+comprobante de pago", "APORTA"),
    (r"\bsubsan(?:o|amos|ar)\b", "SUBSANA"),
    (r"\bradic(?:o|amos|ar)\b", "RADICA"),
    (r"\bhace\s+constar\b", "HACE"),
    (r"\bh[aá]gase\s+constar\b", "HACE"),
    (r"\bcotej(?:ar|o|ose)\b", "COTEJA"),
    (r"\bexp[ií]d(?:ase|e|ir)\s+(?:la |el )?(?:presente )?(?:constancia|copia|oficio)", "EXPIDE"),
    (r"\bdevu[eé]lv(?:ase|e)\s+(?:el |la )?(?:expediente|proceso|escrito)", "DEVUELVE"),
    (r"\bverific(?:ar|ose|a)\b", "VERIFICA"),
    (r"\bincl[uú]y(?:ase|e)\b", "INCLUYE"),
    (r"\bpractic(?:ar|ose|[oó])\s+(?:el |la )?(?:embargo|medida|diligencia)", "PRACTICA"),
    (r"\ben\s+atenci[oó]n\s+(?:al|del)\s+oficio", "RESPONDE"),
    (r"\bme\s+permito\s+dar\s+respuesta", "RESPONDE"),
    (r"\bdando\s+respuesta\b", "RESPONDE"),
    (r"respuesta a (?:su |el )?(?:oficio|comunicaci)", "RESPONDE"),
    (r"inscripci[oó]n\s+(?:del\s+)?embargo", "RESPONDE"),
    (r"\bsolicit[oa]\s+la\s+nulidad\b", "SOLICITA"),
    (r"\bsolicitud\s+de\s+nulidad\b", "SOLICITA"),
    (r"\bsolicit[oa].{0,50}(?:decret|embarg|medida cautelar)", "SOLICITA"),
    (r"\bse\s+solicita\b|\bs[ií]rvase\b|\bse\s+decrete\b|\bse\s+practique\b", "SOLICITA"),
    (r"\bse\s+realiz[oó]\s+la\s+notificaci[oó]n\b", "CUMPLE"),
    (r"\bse\s+(?:surti[oó]|practic[oó])\s+la\s+notificaci", "CUMPLE"),
    (r"\bqued[oó]\s+notificad", "CUMPLE"),
    (r"\bse\s+notific(?:a|ó|o)\b", "CUMPLE"),
    (r"\bnotificaci[oó]n\s+electr[oó]nica\b", "CUMPLE"),
    (r"\binformar?\s+que\s+se\s+realiz", "CUMPLE"),
    (r"\bcertifica(?:mos|n)?\s+que\s+ha(?:n)?\s+prestado\s+el\s+servicio\s+de\s+env[ií]o\b", "CUMPLE"),
    (r"\bdando\s+cumplimiento\b|\bse\s+adjunta\s+el\s+testigo\b", "CUMPLE"),
)

_RE_NUMERAL = re.compile(
    r"(?:^|\n)\s*(?:"
    r"(?:PRIMERO|PRIMERA|SEGUNDO|SEGUNDA|TERCERO|TERCERA|CUARTO|CUARTA|"
    r"QUINTO|QUINTA|SEXTO|SEXTA|S[EÉ]PTIMO|S[EÉ]PTIMA|OCTAVO|OCTAVA|NOVENO|NOVENA|"
    r"DECIMO(?:TERCERO|CUARTO|QUINTO|SEXTO|S[EÉ]PTIMO|OCTAVO|NOVENO)|"
    r"UND[EÉ]CIMO|DUOD[EÉ]CIMO|"
    r"D[EÉ]CIMO(?:\s+(?:PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO))?)"
    r"(?:\s*[.:\-–])"
    r"|(?:\d{1,2}\.\d{1,2})\s*[.)\-–]+\s+(?=[A-ZÁÉÍÓÚÑ$MmPp])"
    r"|(?:[1-9]|1[0-9])\s*[.)\-–]+\s+(?=[A-ZÁÉÍÓÚÑ$0-9MmPp])"
    r")",
    re.IGNORECASE,
)

_MARCAS_PETICION = (
    "PETICIONES",
    "PETICIÓN",
    "PETICION",
    "PRETENSIONES",
    "SOLICITUDES",
    "PRETENDE",
    "MEDIDAS CAUTELARES",
)
_FIN_PETICION = (
    "ANEXOS",
    "FUNDAMENTOS",
    "NOTIFICACIONES",
    "POR LO EXPUESTO",
    "FIRMADO POR",
    "ATENTAMENTE",
    "DOCUMENTO GENERADO",
)
_FIN_RESUELVE = (
    "FIRMADO POR",
    "DOCUMENTO GENERADO",
    "CODIGO DE VERIFICACION",
    "CÓDIGO DE VERIFICACIÓN",
    "NOTIFÍQUESE Y CÚMPLASE",
    "NOTIFIQUESE Y CUMPLASE",
    "NOTIFÍQUESE Y CUMPLASE",
)

# Infinitivos/imperativos que, en el resolutivo, son complemento de ORDENA
# (ORDENA notificar…), no verbos del catálogo.
_COMPLEMENTO_ORDENA = (
    "notificar",
    "notifiquese",
    "archivar",
    "oficiar",
    "oficiese",
    "comunicar",
    "desglosar",
    "entregar",
    "remitir",
    "poner",
    "pongase",
    "hagase",
    "dejar",
    "dejense",
    "incluir",
    "incluyase",
    "devolver",
    "devuelvase",
    "procedase",
    "procede",
    "citar",
    "citese",
    "avaluar",
    "rematar",
    "senalar",
    "señalar",
)

_CATALOGO_CACHE: Optional[dict[str, list["VerboCatalogo"]]] = None
_TODOS_CACHE: Optional[list["VerboCatalogo"]] = None


@dataclass(frozen=True)
class VerboCatalogo:
    id: int
    nombre: str


@dataclass
class IdentificacionVerbo:
    verbo: Optional[str]
    verbo_id: Optional[int]
    fuente: str
    fragmento: str
    numeral: str = ""
    metodo: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _compacto(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _plano(texto))


def _variantes(nombre: str) -> list[str]:
    p = _plano(nombre)
    out = {p, p + "se", p + "n"}
    if p.endswith("a"):
        raiz = p[:-1]
        out.update({raiz + "ar", raiz + "e", raiz + "ese", raiz + "ando"})
    elif p.endswith("e"):
        out.update({p + "r", p[:-1] + "ir", p + "ndo"})
    out.update(_plano(x) for x in _IRREGULARES.get(p, ()))
    # "término" no es TERMINA; "correo" no es CORRE; "hace parte" no es HACE.
    out.discard("termino")
    out.discard("correo")
    out.discard("hace")
    return sorted((v for v in out if v), key=len, reverse=True)


def _parece_ocr_doble(texto: str) -> bool:
    letras = [c for c in (texto or "")[:900] if c.isalpha()]
    if len(letras) < 40:
        return False
    iguales = sum(1 for a, b in zip(letras, letras[1:]) if a.lower() == b.lower())
    return iguales / len(letras) > 0.32


def _desdoblar(texto: str) -> str:
    return re.sub(r"([A-Za-zÁÉÍÓÚáéíóúÑñ])\1", r"\1", texto or "")


def _verbo(id_: int, nombre: Optional[str] = None) -> VerboCatalogo:
    return VerboCatalogo(id_, (nombre or _VERBOS_NOMBRE.get(id_) or "").upper())


def _fallback_todos() -> list[VerboCatalogo]:
    return [_verbo(i, n) for i, n in _VERBOS_NOMBRE.items()]


def _fallback_por_tipo(tipo: str) -> list[VerboCatalogo]:
    ids = _CATALOGO_TIPO_IDS.get((tipo or "").strip().upper(), ())
    return [_verbo(i) for i in ids]


def cargar_catalogo(engine: Any = None) -> tuple[dict[str, list[VerboCatalogo]], list[VerboCatalogo]]:
    """Carga verbos por tipo de documento. Intenta BD; si falla, el dump."""
    global _CATALOGO_CACHE, _TODOS_CACHE
    if _CATALOGO_CACHE is not None and _TODOS_CACHE is not None:
        return _CATALOGO_CACHE, _TODOS_CACHE

    por_tipo: dict[str, list[VerboCatalogo]] = {}
    todos: list[VerboCatalogo] = []
    propio = False
    try:
        engine, propio = take_engine(engine)
        engine.cursor.execute(
            """
            SELECT td.nombre AS tipo, tv.id, tv.nombre
            FROM svp.relacion_documento_verbo r
            JOIN svp.tipos_documentos td ON td.id = r.id_tipo_documento
            JOIN svp.tipos_verbos tv ON tv.id = r.id_tipo_verbo
            ORDER BY td.id, tv.id
            """
        )
        vistos: set[int] = set()
        for row in engine.cursor.fetchall():
            tipo = (row["tipo"] or "").strip().upper()
            item = VerboCatalogo(int(row["id"]), (row["nombre"] or "").strip().upper())
            por_tipo.setdefault(tipo, []).append(item)
            if item.id not in vistos:
                todos.append(item)
                vistos.add(item.id)
        engine.cursor.execute("SELECT id, nombre FROM svp.tipos_verbos ORDER BY id")
        for row in engine.cursor.fetchall():
            vid = int(row["id"])
            if vid not in vistos:
                todos.append(VerboCatalogo(vid, (row["nombre"] or "").strip().upper()))
                vistos.add(vid)
    except Exception:
        por_tipo = {t: _fallback_por_tipo(t) for t in _CATALOGO_TIPO_IDS}
        todos = _fallback_todos()
    finally:
        close_engine(engine, propio)

    _CATALOGO_CACHE, _TODOS_CACHE = por_tipo, todos
    return por_tipo, todos


def catalogo_tipo(tipo: str, engine: Any = None) -> list[VerboCatalogo]:
    por_tipo, _todos = cargar_catalogo(engine)
    tipo_u = (tipo or "").strip().upper()
    lista = list(por_tipo.get(tipo_u) or _fallback_por_tipo(tipo_u))
    vistos: set[int] = set()
    compacta: list[VerboCatalogo] = []
    for v in lista:
        if v.id not in vistos:
            vistos.add(v.id)
            compacta.append(v)
    return compacta


def _indice_marca(upper: str, marcas: Sequence[str], *, desde: int = 0) -> int:
    mejor = -1
    for marca in marcas:
        i = upper.find(marca, desde)
        if i != -1 and (mejor == -1 or i < mejor):
            mejor = i
    return mejor


_MARCAS_RESUELVE = ("RESUELVE", "DECISIÓN", "DECISION")


def _indice_acapite(texto: str, marcas: Sequence[str]) -> int:
    """Acápite de resolutivo: la marca al inicio de línea, no 'decisiones' suelto."""
    upper = texto.upper()
    mejor = -1
    for marca in marcas:
        for m in re.finditer(rf"(?:^|\n)[ \t]*{re.escape(marca.upper())}\b\s*[:.]?", upper):
            pos = m.start()
            if mejor == -1 or pos < mejor:
                mejor = pos
    return mejor


def _juntar_rotulos(texto: str) -> str:
    """«R E S U E L V E» vuelve a ser el acápite. No toca las palabras normales."""

    def _join(m: re.Match) -> str:
        return re.sub(r"\s+", "", m.group(0))

    return re.sub(
        r"\b(?:[A-ZÁÉÍÓÚÑ]\s+){4,}[A-ZÁÉÍÓÚÑ]\b",
        _join,
        texto or "",
    )


def cuerpo_resuelve(texto: str, max_chars: int = 8000) -> str:
    t = _juntar_rotulos(texto or "")
    upper = t.upper()
    inicio = _indice_marca(upper, ("RESUELVE",))
    if inicio == -1:
        cand = _indice_acapite(t, ("DECISIÓN", "DECISION"))
        if cand != -1:
            antes = _plano(t[:cand])
            # «Decisión: Rechazo» repetido en la página siguiente no borra
            # la orden que ya está escrita antes.
            if not re.search(
                r"\b(?:ordenar|rechazar|decretar|librar|admitir|inadmitir|negar|condenar)\b",
                antes,
            ):
                inicio = cand
    if inicio == -1:
        inicio = _indice_acapite(t, ("DECRETA", "DECRETAR"))
    if inicio == -1:
        m = re.search(r"\bDECRETA\s*:", t, re.IGNORECASE)
        if m:
            inicio = m.start()
    if inicio == -1:
        m = re.search(r"(?:^|\n)\s*(PRIMERO|1\s*[.\-)])\s*:?\s*DECRET", t, re.IGNORECASE)
        if m:
            inicio = m.start()
    if inicio == -1:
        inicio = _indice_marca(upper, ("DISPONE",))
    if inicio == -1:
        inicio = _indice_marca(upper, ("MEDIDAS CAUTELARES",))
    if inicio == -1:
        return t[:max_chars]
    fin = len(t)
    corte = _indice_marca(upper, _FIN_RESUELVE, desde=inicio + 8)
    if corte != -1:
        fin = corte
    cuerpo = t[inicio:fin]
    if _resuelve_es_remision(cuerpo):
        dispone = _indice_marca(upper, ("DISPONE",))
        if dispone != -1 and dispone < inicio:
            return t[dispone:inicio][:max_chars].strip()
    return cuerpo[:max_chars].strip()


def _resuelve_es_remision(cuerpo: str) -> bool:
    """«Procédase conforme a lo expuesto»: la orden está en el Dispone, no en el RESUELVE."""
    p = _plano(cuerpo)
    if not re.search(
        r"conforme a lo expuesto|conforme a la parte motiva|en los terminos expuestos",
        p,
    ):
        return False
    return not re.search(
        r"\b(?:decretar|embargo|librar mandamiento|admitir|inadmitir|negar|condenar|levantar|archivar)\b",
        p,
    )


def _seccion_desde(texto: str, inicio: int, max_chars: int) -> str:
    upper = texto.upper()
    fin = len(texto)
    corte = _indice_marca(upper, _FIN_PETICION, desde=inicio + 6)
    if corte != -1 and corte > inicio + 20:
        fin = corte
    return texto[inicio:fin][:max_chars].strip()


def cuerpo_peticiones_memorial(texto: str, max_chars: int = 8000) -> str:
    t = texto or ""
    upper = t.upper()
    preferidas = ("PETICIONES", "PETICIÓN", "PETICION", "SOLICITUDES", "MEDIDAS CAUTELARES")
    chunks: list[str] = []
    for marca in preferidas:
        i = upper.find(marca)
        if i != -1:
            chunks.append(_seccion_desde(t, i, max_chars))
    if chunks:
        return "\n\n".join(chunks)[:max_chars]
    inicio = _indice_marca(upper, ("PRETENSIONES", "PRETENDE"))
    if inicio == -1:
        return t[:max_chars]
    return _seccion_desde(t, inicio, max_chars)


def _partir_numerales(texto: str) -> list[tuple[str, str]]:
    t = texto or ""
    marcas = list(_RE_NUMERAL.finditer(t))
    if not marcas:
        return [("", t.strip())] if t.strip() else []
    partes: list[tuple[str, str]] = []
    for i, m in enumerate(marcas):
        fin = marcas[i + 1].start() if i + 1 < len(marcas) else len(t)
        etiqueta = re.sub(r"\s+", " ", m.group(0)).strip(" \n.:-–")
        cuerpo = t[m.end() : fin].strip()
        cuerpo = re.split(
            r"(?i)\s*Notif[ií]quese\d*(?:\s+y\s+c[uú]mplase)?\s*[,.]?"
            r"(?=\s*(?:\[|$|[A-ZÁÉÍÓÚÑ]{2,}\b))",
            cuerpo,
            maxsplit=1,
        )[0]
        # La página siguiente repite el membrete («Decisión:», «República»).
        # No es otro numeral.
        cuerpo = re.split(
            r"(?i)\n\s*(?:rep[uú]blica de colombia|decisi[oó]n\s*:)",
            cuerpo,
            maxsplit=1,
        )[0].strip()
        if cuerpo:
            partes.append((etiqueta.upper(), cuerpo))
    return partes


def _buscar_frases(texto: str, por_nombre: dict[str, VerboCatalogo]) -> list[tuple[int, VerboCatalogo, str]]:
    hits: list[tuple[int, VerboCatalogo, str]] = []
    for patron, nombre in _FRASES:
        cat = por_nombre.get(nombre)
        if cat is None:
            continue
        for m in re.finditer(patron, texto, re.IGNORECASE):
            hits.append((m.start(), cat, m.group(0)))
    return hits


def _buscar_regex(texto: str, catalogo: Sequence[VerboCatalogo]) -> list[IdentificacionVerbo]:
    if not texto or not catalogo:
        return []
    fuentes = [texto]
    if _parece_ocr_doble(texto):
        fuentes.append(_desdoblar(texto))
    por_nombre = {v.nombre: v for v in catalogo}
    crudos: list[tuple[int, VerboCatalogo, str]] = []
    original = texto
    plano = ""
    for fuente in fuentes:
        plano = _plano(fuente)
        crudos.extend(_buscar_frases(fuente, por_nombre))
        crudos.extend(_buscar_frases(plano, por_nombre))
        cortos_ok = {"FIJA", "CORRE"}
        for verbo in catalogo:
            for var in _variantes(verbo.nombre):
                if len(var) < 4 and verbo.nombre not in cortos_ok:
                    continue
                patron = rf"(?<![a-z0-9]){re.escape(var)}(?![a-z0-9])"
                for m in re.finditer(patron, plano):
                    ctx = plano[m.start() : m.start() + 48]
                    if verbo.nombre == "CONCEDE" and re.search(r"termino|plazo|dias", ctx):
                        continue
                    if verbo.nombre == "NIEGA" and re.search(r"ningun", plano[max(0, m.start() - 12) : m.start() + 20]):
                        continue
                    crudos.append((m.start(), verbo, m.group(0)))
        if crudos:
            break

    # Un hit por posición (el verbo de nombre más largo).
    por_pos: dict[int, tuple[VerboCatalogo, str]] = {}
    for pos, verbo, frag in sorted(crudos, key=lambda x: (-len(x[1].nombre), x[0])):
        if pos in por_pos:
            continue
        solapa = False
        for p in list(por_pos):
            if abs(p - pos) <= 2:
                solapa = True
                break
        if solapa:
            continue
        por_pos[pos] = (verbo, frag)

    ordenados = sorted(por_pos.items(), key=lambda kv: kv[0])
    vistos: set[int] = set()
    out: list[IdentificacionVerbo] = []
    for pos, (verbo, frag) in ordenados:
        if verbo.id in vistos:
            continue
        vistos.add(verbo.id)
        ancho = 900 if verbo.nombre in {"TERMINA", "ARCHIVA", "LEVANTA", "ORDENA", "REQUIERE", "DECRETA", "NIEGA"} else 240
        snippet = original[max(0, pos) : min(len(original), pos + ancho)] if pos < len(original) else frag
        out.append(
            IdentificacionVerbo(
                verbo.nombre,
                verbo.id,
                FUENTE_REGEX,
                recortar_en_limite(snippet or frag, 900),
                metodo=FUENTE_REGEX,
            )
        )
    return out


def _regex_por_numerales(
    texto: str,
    catalogo: Sequence[VerboCatalogo],
) -> list[IdentificacionVerbo]:
    partes = _partir_numerales(texto)
    if not partes:
        return _filtrar_complementos(_buscar_regex(texto, catalogo), catalogo)
    out: list[IdentificacionVerbo] = []
    ya: list[str] = []
    for etiqueta, cuerpo in partes:
        plano_c = _plano(cuerpo)[:500]
        if plano_c and any(
            difflib.SequenceMatcher(None, plano_c, prev).ratio() >= 0.92 for prev in ya
        ):
            continue
        if _numeral_omitible(cuerpo):
            continue
        if plano_c:
            ya.append(plano_c)
        hit = _verbo_de_numeral(cuerpo, catalogo)
        if hit is None:
            continue
        hit.numeral = etiqueta
        hit.fragmento = f"{etiqueta}: {cuerpo[:1200]}".strip()
        out.append(hit)
    return out


def _falso_positivo_verbo(nombre: str, cuerpo: str) -> bool:
    """Hits que el LLM corregía: no son el acto del numeral."""
    p = _plano(cuerpo)
    cabeza = p[:160]
    if nombre == "DECRETA" and re.search(
        r"antes de decretar|previo a decretar|sin perjuicio de decretar|no se decreta|"
        r"no se accede a decretar|decretar la terminacion",
        cabeza,
    ):
        return True
    if nombre == "LEVANTA" and re.search(
        r"no se ordena el levantamiento|no fueron decretadas|no se decretaron|no se decreto|"
        r"sin que se hayan decretado|toda vez que no se decret|no hay lugar a levantar|"
        r"previo a ordenar el levantamiento|para efectos del levantamiento|"
        r"preste caucion|prestar caucion",
        p[:400],
    ):
        return True
    if nombre == "ORDENA" and re.match(r"no\s+(?:se\s+)?ordenar?\b", p):
        return True
    if nombre == "NIEGA" and re.search(r"\bningun", p[:40]):
        return True
    if nombre == "NIEGA" and re.search(
        r"antes de decretar|previo a decretar|para efectos de decretar|"
        r"dicha informacion puede ser adquirida|se ordena oficiar",
        p,
    ) and not re.search(r"\bniega\b|se niega|no se decreta|no acceder", p[:220]):
        return True
    if nombre == "ARCHIVA" and not re.search(
        r"archiv(?:ese|ense)|se archiva|procedase.{0,30}archiv|"
        r"se ordena el archivo|ordenar el archivo|archivar el (?:proceso|expediente)|"
        r"archivo definitivo|procediendo.{0,40}al archivo|"
        r"archivo de las presentes diligencias",
        p,
    ):
        return True
    if nombre == "CONCEDE" and re.search(r"termino|plazo|dias", p[:80]) and "recurso" not in p[:120]:
        return True
    if nombre == "APRUEBA" and re.match(
        r"(?:condenes(?:e)?|condenar)\s+en\s+costas", p
    ):
        return True
    if (
        nombre == "APRUEBA"
        and re.search(r"condenese|condena", p[:80])
        and "liquidacion" not in p
        and "costas" not in p
    ):
        return True
    if nombre == "DECRETA" and re.match(r"notif", p):
        return True
    if nombre == "HACE" and "hace parte" in p:
        return True
    if nombre == "HACE" and re.search(r"notific", p):
        return True
    if nombre == "SOLICITA" and re.search(r"solicitud elevada|visto el informe", cabeza):
        return True
    if nombre == "CORRE" and "traslado" not in p and re.search(r"correo|electron", p[:80]):
        return True
    if nombre == "INTERPONE" and re.search(r"conced|admite(?:se)? el recurso", cabeza):
        return True
    if nombre == "DECRETA" and re.search(r"levantamiento", cabeza):
        return True
    if nombre == "TERMINA" and re.search(r"desistimiento tacito", p) and not re.search(
        r"declarar? terminad|da por terminad|se termina el proceso", p
    ):
        return True
    if nombre == "TERMINA" and re.search(r"termin(?:ar|acion) el contrato", p) and not re.search(
        r"termin(?:ar|acion) del proceso", p
    ):
        return True
    if nombre == "ARCHIVA" and re.search(
        r"archivo digital|archivos adjuntos|numero de archivo", p
    ):
        return True
    if nombre == "TERMINA" and re.search(r"terminos de esta|en los terminos", p[:80]):
        return True
    if nombre == "NOTIFICA" and re.search(
        r"se realizo|se surtio|quedo notificado|se notifica", p
    ):
        return True
    if nombre == "ADMITE" and re.search(r"no se admite|inadmit", p[:80]):
        return True
    if nombre == "RECHAZA" and re.search(r"sin rechazar|no se rechaza", p[:80]):
        return True
    if nombre == "REQUIERE" and re.search(r"no se requiere", p[:50]):
        return True
    if nombre == "LIQUIDA" and re.search(r"aprueb", p[:60]) and "se procede" not in p[:80]:
        return True
    return False


def _orden_negada(cuerpo: str) -> bool:
    """«No se ordena / no decretar»: el numeral niega el acto, no lo profiere."""
    p = _plano(cuerpo)
    if re.match(
        r"no\s+(?:se\s+)?(?:ordena|ordenar|decreta|decretar|condena|condenar|levanta)\b",
        p,
    ):
        return True
    return bool(
        re.search(
            r"no se ordena el levantamiento|no fueron decretadas|no hay lugar a levantar",
            p[:220],
        )
    )


def _texto_ilegible(texto: str) -> bool:
    """PDF sin capa de texto: no se inventa la pretensión a partir de (cid:)."""
    t = texto or ""
    if t.count("(cid:") >= 4:
        return True
    if len(t) < 80:
        return False
    letras = len(re.findall(r"[A-Za-zÁÉÍÓÚáéíóúñÑ]", t))
    return letras / len(t) < 0.22


def _numeral_omitible(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    if len(p) < 8:
        return True
    if _orden_negada(cuerpo):
        return True
    if re.match(
        r"^(?:o\s+)?(?:notif(?:ique|iquese|icar)(?: y c[uú]?mplase)?|"
        r"notificar (?:la presente|este auto|esta providencia)|"
        r"c[uú]?mplase|ejecutori)",
        p,
    ):
        return True
    if re.match(r"^(?:limitar|limitense|se limita)", p):
        return True
    if _es_librar_oficio_no_mandamiento(cuerpo):
        return True
    if re.search(r"conceder un termino.{0,140}subsan", p):
        return True
    if re.search(
        r"(?:termino|plazo)\s+de\s+(?:cinco|5)\s*(?:\(\s*5\s*\))?\s*dias\s+para\s+pagar|"
        r"(?:cinco|5)\s*(?:\(\s*5\s*\))?\s*dias\s+para\s+pagar.{0,120}(?:diez|10)\s*(?:\(\s*10\s*\))?\s*dias\s+para\s+(?:proponer\s+)?excepcion|"
        r"(?:diez|10)\s*(?:\(\s*10\s*\))?\s*dias\s+para\s+(?:proponer\s+)?excepcion",
        p[:400],
    ) and not re.search(r"librar\s+mandamiento|\$\s*[\d.,]+", p[:220]):
        return True
    return bool(re.search(r"se resolvera sobre las restantes", p[:160]))


def _regex_cubre_numerales(
    hits: Sequence[IdentificacionVerbo],
    partes: Sequence[tuple[str, str]],
) -> bool:
    """True si cada numeral con acto ya tiene verbo regex: no hace falta el LLM."""
    if not hits:
        return False
    if not partes:
        return True
    cubiertos = {(h.numeral or "").strip().upper() for h in hits if h.verbo}
    for et, cuerpo in partes:
        if _numeral_omitible(cuerpo):
            continue
        if (et or "").strip().upper() not in cubiertos:
            return False
    return True


def _verbo_de_numeral(
    cuerpo: str,
    catalogo: Sequence[VerboCatalogo],
) -> Optional[IdentificacionVerbo]:
    """Un verbo de catálogo por numeral. El infinitivo del complemento no cuenta."""
    if _es_librar_oficio_no_mandamiento(cuerpo) or _orden_negada(cuerpo):
        return None
    por_nombre = {v.nombre: v for v in catalogo}
    plano = _plano(cuerpo)
    palabras = [p for p in plano.split() if p != "resuelve"]
    cabeza = " ".join(palabras[:14])
    original_cabeza = cuerpo.strip()[:1200]
    # «Condénese en costas» es la condena, aunque el catálogo del auto
    # no liste el verbo y más abajo se diga que la liquidación se apruebe.
    if re.match(r"(?:condenes(?:e)?|condenar)\s+en\s+costas\b", plano):
        cat_c = por_nombre.get("CONDENA")
        if cat_c is None:
            cat_c = next(
                (v for v in (_TODOS_CACHE or []) if v.nombre == "CONDENA"),
                None,
            )
        if cat_c is None:
            cat_c = _verbo(44, "CONDENA")
        return IdentificacionVerbo(
            cat_c.nombre,
            cat_c.id,
            FUENTE_REGEX,
            recortar_en_limite(original_cabeza, 900),
            metodo=FUENTE_REGEX,
        )

    for patron, nombre in _FRASES:
        cat = por_nombre.get(nombre)
        if cat is None:
            continue
        zonas = (original_cabeza, cabeza)
        # «DECRÉTESE el embargo» va después de «accede» y con tilde:
        # hay que mirar el numeral entero, no solo las primeras palabras.
        if nombre == "DECRETA":
            zonas = (original_cabeza, cabeza, plano[:700])
        if not any(re.search(patron, z, re.IGNORECASE) for z in zonas):
            continue
        if _falso_positivo_verbo(nombre, cuerpo):
            continue
        return IdentificacionVerbo(
            cat.nombre, cat.id, FUENTE_REGEX, recortar_en_limite(original_cabeza, 900), metodo=FUENTE_REGEX
        )

    mejor: Optional[tuple[int, int, VerboCatalogo]] = None
    for verbo in catalogo:
        for var in _variantes(verbo.nombre):
            if len(var) < 4:
                continue
            m = re.search(rf"(?:^|(?<=\s)){re.escape(var)}\b", cabeza)
            if not m:
                continue
            cand = (m.start(), -len(var), verbo)
            if mejor is None or cand < mejor:
                mejor = cand
    if mejor:
        nombre = mejor[2].nombre
        if nombre == "LIBRA" and _es_librar_oficio_no_mandamiento(cuerpo):
            return None
        if _falso_positivo_verbo(nombre, cuerpo):
            mejor = None
        else:
            return IdentificacionVerbo(
                nombre, mejor[2].id, FUENTE_REGEX, recortar_en_limite(original_cabeza, 900), metodo=FUENTE_REGEX
            )

    decreta = por_nombre.get("DECRETA")
    if decreta is not None and _es_numeral_decreta_medida(cuerpo):
        return IdentificacionVerbo(
            decreta.nombre, decreta.id, FUENTE_REGEX, recortar_en_limite(original_cabeza, 900), metodo=FUENTE_REGEX
        )

    ordena = por_nombre.get("ORDENA")
    if ordena is not None:
        alts = "|".join(re.escape(x) for x in _COMPLEMENTO_ORDENA)
        if re.search(
            rf"(?:^|(?:se|procede(?:se)?(?:\s+a)?)\s+)(?:{alts})\b",
            cabeza,
        ):
            return IdentificacionVerbo(
                ordena.nombre, ordena.id, FUENTE_REGEX, recortar_en_limite(original_cabeza, 900), metodo=FUENTE_REGEX
            )
        if re.match(r"(?:procedase|procede)\b.*\barchiv", cabeza):
            archiva = por_nombre.get("ARCHIVA") or ordena
            return IdentificacionVerbo(
                archiva.nombre, archiva.id, FUENTE_REGEX, recortar_en_limite(original_cabeza, 900), metodo=FUENTE_REGEX
            )

    hits = _filtrar_complementos(_buscar_regex(original_cabeza, catalogo), catalogo)
    for h in hits:
        if h.verbo and not _falso_positivo_verbo(h.verbo, cuerpo):
            return h
    return None


def _filtrar_complementos(
    hits: list[IdentificacionVerbo],
    catalogo: Sequence[VerboCatalogo],
) -> list[IdentificacionVerbo]:
    """Quita infinitivos del complemento cuando ya está ORDENA, PRETENDE o CUMPLE."""
    nombres = {h.verbo for h in hits if h.verbo}
    if "ORDENA" in nombres:
        hits = [h for h in hits if h.verbo not in {"NOTIFICA", "PRACTICA", "INCLUYE"}]
    if "PRETENDE" in nombres:
        hits = [h for h in hits if h.verbo == "PRETENDE"]
    if "CUMPLE" in nombres:
        hits = [h for h in hits if h.verbo != "NOTIFICA"]
    permitidos = {v.id for v in catalogo}
    return [h for h in hits if h.verbo_id in permitidos]


def _fusionar_verbos_llm(
    regex: list[IdentificacionVerbo],
    llm: list[IdentificacionVerbo],
) -> list[IdentificacionVerbo]:
    """Conserva un acto por numeral; el LLM puede cambiar el verbo del regex."""
    if not regex:
        return llm
    por_num: dict[str, IdentificacionVerbo] = {}
    for h in llm:
        key = (h.numeral or "").strip().upper()
        if key and key not in por_num:
            por_num[key] = h
    fused: list[IdentificacionVerbo] = []
    vistos = set()
    for h in regex:
        key = (h.numeral or "").strip().upper()
        alt = por_num.get(key)
        if alt:
            fused.append(
                IdentificacionVerbo(
                    alt.verbo,
                    alt.verbo_id,
                    FUENTE_LLM,
                    h.fragmento or alt.fragmento,
                    h.numeral or alt.numeral,
                    metodo=FUENTE_LLM,
                )
            )
            vistos.add(key)
        else:
            fused.append(h)
    for key, alt in por_num.items():
        if key not in vistos:
            fused.append(alt)
    return fused


def _llm_verbos(
    tipo: str,
    texto: str,
    catalogo: Sequence[VerboCatalogo],
    *,
    model: Optional[str] = None,
    ollama_url: Optional[str] = None,
    sugeridos: Optional[Sequence[IdentificacionVerbo]] = None,
    numerales: Optional[Sequence[tuple[str, str]]] = None,
) -> list[IdentificacionVerbo]:
    if not texto.strip() or not catalogo:
        return []

    from app.clasificador.llm_cliente import completar_json

    lista = "\n".join(f"- {v.nombre} (id={v.id})" for v in catalogo)
    sug = ""
    if sugeridos:
        lineas = [
            f"- numeral={s.numeral or '?'} {s.verbo} (id={s.verbo_id}) «{(s.fragmento or '')[:120]}»"
            for s in sugeridos
            if s.verbo
        ]
        if lineas:
            sug = (
                "Candidatos regex (pueden ser falsos: DECRETA en «antes de decretar», "
                "APRUEBA en «condénese»):\n" + "\n".join(lineas) + "\n\n"
            )
    nums = ""
    if numerales:
        bloques = [f"[{et or 'CUERPO'}]\n{(cuerpo or '')[:700]}" for et, cuerpo in list(numerales)[:24]]
        nums = "Numerales:\n" + "\n\n".join(bloques) + "\n\n"
    prompt = (
        "Eres un clasificador de verbos procesales colombianos (SVP).\n"
        f"Tipo de documento: {tipo}\n"
        "Elige uno o varios verbos SOLO del catálogo de este tipo de documento. "
        "No inventes verbos ni uses nombres que no estén en la lista.\n"
        "Formas flexionadas se normalizan al catálogo (Librar→LIBRA, Niégase→NIEGA, "
        "Apruébese→APRUEBA, Declarar terminado→TERMINA si TERMINA está en el catálogo).\n"
        "Si el numeral es «Notificar…» o «Notifíquese…», el verbo es ORDENA y "
        "«notificar…» es el complemento directo, no el verbo NOTIFICA. "
        "Igual que en la demanda: PRETENDE + «librar mandamiento…»; librar no es otro verbo.\n"
        "Si el auto oficia o dice que ANTES de decretar hay que hacer otra cosa, no uses DECRETA.\n"
        f"Catálogo:\n{lista}\n\n"
        f"{sug}{nums}"
        f"Texto:\n{texto[:4500]}\n\n"
        'Responde JSON: {"verbos": [{"nombre": "ORDENA", "id": 18, "fragmento": "Notificar a la parte", "numeral": "SEGUNDO"}]}'
    )
    try:
        data = completar_json(
            "Responde solo JSON válido.",
            prompt,
            model=model,
            ollama_url=ollama_url,
        )
    except Exception:
        return []
    filas = data.get("verbos") if isinstance(data, dict) else None
    if not isinstance(filas, list):
        uno = data.get("nombre") if isinstance(data, dict) else None
        filas = [{"nombre": uno, "id": data.get("id"), "fragmento": data.get("fragmento")}] if uno else []

    por_nombre = {v.nombre: v for v in catalogo}
    por_id = {v.id: v for v in catalogo}
    out: list[IdentificacionVerbo] = []
    vistos: set[tuple[int, str, str]] = set()
    for fila in filas:
        if not isinstance(fila, dict):
            continue
        nombre = str(fila.get("nombre") or "").strip().upper()
        vid = fila.get("id")
        cat = por_nombre.get(nombre)
        if cat is None and vid is not None:
            try:
                cat = por_id.get(int(vid))
            except (TypeError, ValueError):
                cat = None
        if cat is None:
            continue
        numeral = str(fila.get("numeral") or "").strip()
        frag = recortar_en_limite(str(fila.get("fragmento") or texto[:900]), 900)
        clave = (cat.id, numeral.upper(), frag[:40])
        if clave in vistos:
            continue
        vistos.add(clave)
        out.append(
            IdentificacionVerbo(
                cat.nombre,
                cat.id,
                FUENTE_LLM,
                frag,
                numeral,
                metodo=FUENTE_SINONIMO if nombre != cat.nombre else FUENTE_LLM,
            )
        )
    return out


def _es_inadmision(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    if "inadmit" in n:
        return True
    if _es_auto_mandamiento(nombre_pdf, texto):
        return False
    if _escrito_pide_nulidad(texto):
        return False
    res = _plano(cuerpo_resuelve(texto or "")[:2500])
    if not res:
        return False
    return bool(
        re.search(
            r"inadmit(?:ase|irse|ir|e)\s+(?:la )?(?:presente )?demanda|"
            r"se inadmite\s+(?:la )?(?:presente )?demanda",
            res,
        )
    )


def _es_subsanacion(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if "subsan" in n:
        return True
    return bool(
        re.search(r"asunto\s+subsanacion", t)
        or re.search(r"subsanar la demanda", t)
        or re.search(r"finalidad de subsanar", t)
    )


def _es_impulso_procesal(nombre_pdf: str, texto: str) -> bool:
    nc = _compacto(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if "impulso" in nc:
        return True
    return bool(
        re.search(r"impulso procesal", t)
        or re.search(r"(?:solicitar|allegar|allega)\s+(?:un |el )?impulso", t)
    )


def _es_sustitucion_poder(nombre_pdf: str, texto: str) -> bool:
    nc = _compacto(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if "sustitucion" in nc and "poder" in nc:
        return True
    if re.search(r"radicar demanda|demanda ejecutiva", t) and re.search(
        r"archivo(?:s)? adjunto", t
    ):
        return False
    return bool(
        re.search(r"memorial de sustitucion", t)
        or re.search(r"por medio del presente.{0,80}sustitu", t)
        or (
            re.search(r"sustitucion de poder", t)
            and not re.search(r"archivos? adjuntos?", t[:900])
        )
    )


def _es_interpone_recurso(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if re.search(r"apelacion|reposicion|suplica|queja", n) and not re.search(
        r"concede|admite|niega", n
    ):
        return True
    return bool(
        re.search(r"interpong[oa]s?.{0,60}recurso", t)
        or re.search(r"interponer\s+(?:el )?recurso", t)
    )


def _es_aporta_liquidacion(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:2500])
    if "liquidacion" in n and re.search(r"credito|aporte|memorial|escrito", n):
        return True
    return bool(re.search(r"aport[oa]s?.{0,40}liquidaci", t))


def _es_aporta_soporte(nombre_pdf: str, texto: str) -> bool:
    """Tercero o parte allega comprobante (retención, depósito, inscripción)."""
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:4000])
    if re.search(r"aport[ao]", n) and re.search(
        r"soporte|retencion|salarial|deposito|embargo", n
    ):
        return True
    return bool(
        re.search(r"ultimo descuento", t)
        or re.search(r"retencion salarial", t)
        or re.search(r"comprobante de pago.{0,80}deposito", t)
        or re.search(r"envio comprobante de pago.{0,80}retencion", t)
    )


def _es_descorre_traslado(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:2500])
    if "descorre" in n:
        return True
    return bool(re.search(r"descorre(?:r)?(?:\s+el)?\s+traslado", t))


def _es_cumple_notificacion(nombre_pdf: str, texto: str) -> bool:
    if es_testigo_notificacion_parte(nombre_pdf, texto) or es_remision_notificacion_parte(
        nombre_pdf, texto
    ):
        return True
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:4000])
    if re.search(r"notific", n) and not re.search(r"requiere|prorroga|inadmit|rechaz", n):
        return True
    if re.search(r"cumpl(?:e|imiento).{0,24}requerim", n):
        return True
    if re.search(r"allegacumplimiento|cumplimientorequerimiento", n.replace(" ", "")):
        return True
    return bool(
        re.search(r"se realizo la notificaci", t)
        or re.search(r"se surtio la notificaci", t)
        or re.search(r"quedo notificado", t)
        or re.search(r"informar que se realiz", t)
        or re.search(r"se notifica el auto admisorio", t)
        or re.search(r"cumplimiento\s+(?:al|del)\s+requerimiento", t)
    )


def _remite_link_expediente(texto: str) -> bool:
    """El juzgado remite el enlace. La solicitud citada debajo del «De:» no es otro acto."""
    m = re.search(r"(?im)\n\s*De\s*:", texto or "")
    cabeza = (texto or "")[: m.start() if m and m.start() > 150 else 1200]
    p = _plano(cabeza)
    return bool(
        re.search(
            r"me permito remitir (?:el enlace|trazabilidad del link)|"
            r"enlace correspondiente al expediente|"
            r"link del expediente",
            p,
        )
    )


def _verbo_fijo_constancia(nombre_pdf: str, texto: str) -> Optional[str]:
    n = _plano(nombre_pdf or "")
    nc = _compacto(nombre_pdf or "")
    t = _plano((texto or "")[:2000])
    if (
        "haceconstar" in nc
        or "informesecretar" in nc
        or re.search(r"hace ?constar|informe secretar|publicacionestado|publicacion de estado", n)
        or re.search(
            r"hace constar|informe secretarial|ingresa a despacho|"
            r"constancia secretarial|a despacho.{0,120}s[ií]rvase proveer|"
            r"constancia digital de publicacion|notificacion por estado|"
            r"quedo radicad",
            t[:500],
        )
    ):
        return "HACE"
    if re.search(r"envio|remitir|remision", n) and re.search(r"oficio|auto", n):
        return "CUMPLE"
    if re.search(r"me permito remitir (?:el |los )?oficio|constancia de envio", t[:700]):
        return "CUMPLE"
    if _remite_link_expediente(texto):
        return "CUMPLE"
    if re.search(r"entrega|notificacion oficio", n) or (
        re.search(r"notificacion oficio|oficio civil", t[:400])
        and re.search(r"se completo la entrega|el mensaje se entrego|postmaster", t[:500])
    ):
        return "CUMPLE"
    if re.search(r"notific", n) or re.search(r"quedo notificado|se surtio la notificaci", t[:500]):
        return "CUMPLE"
    if "traslado" in n or re.search(r"se corre traslado|corrase traslado", t[:400]):
        return "CORRE"
    if re.search(r"cotej", n) or re.search(r"se cotej", t[:400]):
        return "COTEJA"
    return None


def _ventana(tipo: str, texto: str) -> str:
    tipo_u = (tipo or "").strip().upper()
    if tipo_u in {AUTO, SENTENCIA}:
        return cuerpo_resuelve(texto)
    if tipo_u == MEMORIAL:
        return cuerpo_peticiones_memorial(texto)
    if tipo_u == CONSTANCIA:
        t = texto or ""
        corte = _indice_marca(t.upper(), ("APRUEBESE", "APRUEBÉSE", "RESUELVE", "NOTIFÍQUESE", "NOTIFIQUESE"))
        if 200 < corte < len(t):
            return t[:corte].strip()
        return t[:2500]
    return (texto or "")[:8000]


_CORTE_CONCEPTO_LIBRA = (
    "todo lo anterior",
    "articulo 431",
    "artículo 431",
    "dentro de los cinco",
    "edificio ",
    "tel:",
    "juzgado ",
    "rama judicial",
    "república de colombia",
    "republica de colombia",
    "sobre las costas",
    "sobre costas se",
    "notifíquese a la parte",
    "notifiquese a la parte",
    "notificar a la demandad",
)


def _es_auto_mandamiento(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    if "mandamiento" in n or ("libra" in n and "pago" in n):
        return True
    res = _plano(cuerpo_resuelve(texto or "")[:1800])
    return bool(re.search(r"librar?\s+mandamiento(?:\s+de\s+pago)?", res))


def _es_niega_ejecucion(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    if not re.search(r"\bnieg|\bdenieg", p):
        return False
    return bool(
        re.search(
            r"niega de plano|orden de ejecucion pretendida|se niega.{0,40}ejecucion|"
            r"niega.{0,40}mandamiento|niega.{0,40}pretension",
            p,
        )
    )


def _es_concepto_pago(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    if _es_notificar_resuelve(cuerpo) or _es_personeria(cuerpo) or _es_costas_diferidas(cuerpo):
        return False
    if _es_traslado_excepciones(cuerpo):
        return False
    return bool(
        re.search(
            r"por la suma|por el equivalente|por los intereses|por concepto|"
            r"capital|interes(?:es)? moratori|reditos|pagare|titulo valor|"
            r"mill(?:on|ones)|\$\s*\d|mas los intereses",
            p,
        )
    )


def _es_notificar_resuelve(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    return bool(re.search(r"^(?:notif(?:ique|iquese|icar)\b)", p)) or p.startswith(
        "notificar este"
    )


def _es_personeria(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    if re.search(r"abstenerse de reconoc", p[:160]):
        return False
    return "personeria" in p[:120] or (
        "reconoc" in p[:80] and "apoderad" in p[:200]
    )


def _es_costas_diferidas(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    return bool(re.search(r"costas.+(resolvera|resolveran|oportunidad|oportunamente)", p[:160]))


def _es_traslado_excepciones(cuerpo: str) -> bool:
    p = _plano(cuerpo)
    return bool(re.search(r"hagase saber|formule excepciones|para que excepcione", p[:160]))


def _cortar_cola_concepto(cuerpo: str) -> str:
    t = cuerpo or ""
    plano_full = t
    mejor = len(t)
    low = t.lower()
    for marca in _CORTE_CONCEPTO_LIBRA:
        i = low.find(marca)
        if i != -1 and i > 40:
            mejor = min(mejor, i)
    return plano_full[:mejor].strip()


_RE_SUBNUM_PAGO = re.compile(
    r"(?<![$\d.])(\d{1,2}\.\d{1,2})(?:\s*[.)\-–]+\s+|\s+)(?=[A-ZÁÉÍÓÚÑMm$Pp])"
)


def _partir_conceptos_pago(cuerpo: str, et_padre: str) -> list[tuple[str, str]]:
    """Capital, intereses y pagarés dentro de 'LIBRAR mandamiento… por las siguientes sumas'."""
    t = cuerpo or ""
    m = re.search(
        r"por las siguientes (?:sumas|cantidades|obligaciones)\s*:",
        t,
        re.IGNORECASE,
    )
    if m:
        t = t[m.end() :]
    t = _cortar_cola_concepto(t)
    if not t.strip():
        return []

    sub = list(_RE_SUBNUM_PAGO.finditer(t))
    if sub:
        out: list[tuple[str, str]] = []
        cabeza = _cortar_cola_concepto(t[: sub[0].start()]).strip()
        pl_cab = _plano(cabeza)
        solo_pagare = bool(re.search(r"^por el pagare", pl_cab)) and "capital" not in pl_cab and "interes" not in pl_cab
        if cabeza and _es_concepto_pago(cabeza) and not solo_pagare:
            out.append((et_padre or "1", cabeza))
        for i, mm in enumerate(sub):
            fin = sub[i + 1].start() if i + 1 < len(sub) else len(t)
            item = _cortar_cola_concepto(t[mm.end() : fin]).strip()
            if item:
                out.append((mm.group(1), item))
        return out

    cortes = list(
        re.finditer(
            r"(?:^|\n|[.])\s*(?:[-–•]\s*)?(?:por la suma|por el equivalente|por los intereses|"
            r"por concepto de|por valor de|por \$\s*\d|m[aá]s los intereses)",
            t,
            re.IGNORECASE,
        )
    )
    if len(cortes) >= 1:
        out = []
        pagare = ""
        cabeza = t[: cortes[0].start()]
        pm = re.search(r"pagar[eé]\s*(?:n[o°.]+\s*)?[\w\-]+", cabeza, re.IGNORECASE)
        if pm:
            pagare = pm.group(0).strip()
        for i, mm in enumerate(cortes):
            fin = cortes[i + 1].start() if i + 1 < len(cortes) else len(t)
            item = _cortar_cola_concepto(t[mm.start() : fin]).strip(" \n\t-–•")
            if not item:
                continue
            pm2 = re.search(r"pagar[eé]\s*(?:n[o°.]+\s*)?[\w\-]+", item, re.IGNORECASE)
            if pm2:
                pagare = pm2.group(0).strip()
            if pagare and _plano(pagare) not in _plano(item):
                item = f"{pagare}. {item}"
            out.append((f"{et_padre}-{i+1}", item))
        return out
    return []


def _verbos_mandamiento(
    texto: str,
    catalogo: Sequence[VerboCatalogo],
) -> list[IdentificacionVerbo]:
    por_nombre = {v.nombre: v for v in catalogo}
    libra = por_nombre.get("LIBRA") or _verbo(15, "LIBRA")
    ordena = por_nombre.get("ORDENA") or _verbo(18, "ORDENA")
    niega = por_nombre.get("NIEGA") or _verbo(17, "NIEGA")
    ventana = cuerpo_resuelve(texto) or (texto or "")
    partes = _partir_numerales(ventana)
    if not partes:
        partes = [("", ventana)]

    intro = ""
    m0 = _RE_NUMERAL.search(ventana)
    if m0:
        intro = ventana[: m0.start()]
    intro_libra = bool(re.search(r"librar?\s+mandamiento", _plano(intro + " " + partes[0][1][:200])))

    out: list[IdentificacionVerbo] = []

    def _add(verbo: VerboCatalogo, etiqueta: str, frag: str) -> None:
        cuerpo = re.sub(r"\s+", " ", frag).strip()
        if len(cuerpo) < 12:
            return
        if verbo.nombre == "LIBRA":
            pl = _plano(cuerpo)
            if not re.search(r"capital|interes|reditos|equivalente|por la suma|por valor|\$\s*\d", pl):
                return
        out.append(
            IdentificacionVerbo(
                verbo.nombre,
                verbo.id,
                FUENTE_REGEX,
                cuerpo[:900],
                numeral=etiqueta,
                metodo=FUENTE_REGEX,
            )
        )

    for et, cuerpo in partes:
        pl = _plano(cuerpo)
        if _es_niega_ejecucion(cuerpo):
            _add(niega, et, cuerpo)
            continue
        if _es_notificar_resuelve(cuerpo) or _numeral_omitible(cuerpo):
            continue
        if _es_costas_diferidas(cuerpo) or _es_traslado_excepciones(cuerpo):
            continue
        if re.search(r"dese?le a (?:esta |la )?demanda el tr[aá]mite", pl[:160]):
            continue
        if _es_personeria(cuerpo):
            reconoce = por_nombre.get("RECONOCE") or _verbo(46, "RECONOCE")
            _add(reconoce, et, cuerpo)
            continue
        if re.match(r"adviert", pl):
            continue
        if (
            "librar" in pl[:90]
            or "mandamiento de pago" in pl[:120]
            or (intro_libra and _es_concepto_pago(cuerpo))
        ):
            internos = _partir_conceptos_pago(cuerpo, et or "1")
            if internos:
                for et2, item in internos:
                    if _es_niega_ejecucion(item):
                        _add(niega, et2, item)
                    elif _es_concepto_pago(item) and not _es_costas_diferidas(item):
                        _add(libra, et2, item)
                for m in re.finditer(
                    r"(?:^|\n)\s*(\d+)\s*[.)]\s+(Respecto de[\s\S]{10,1200}?se niega[\s\S]{0,900})",
                    cuerpo,
                    re.IGNORECASE,
                ):
                    _add(niega, m.group(1), m.group(2))
                continue
            if _es_concepto_pago(cuerpo) and not _es_costas_diferidas(cuerpo):
                _add(libra, et or "LIBRA", cuerpo)
            continue
        hit = _verbo_de_numeral(cuerpo, catalogo)
        if hit is not None:
            if hit.verbo == "LIBRA" and not _es_concepto_pago(cuerpo):
                continue
            hit.numeral = et
            hit.fragmento = f"{et}: {cuerpo[:900]}".strip()
            out.append(hit)

    if intro_libra and not any(h.verbo == "LIBRA" for h in out):
        _add(libra, "LIBRA", intro or ventana[:400])
    return out


def _num_oficio(texto: str, nombre_pdf: str = "") -> str:
    t = (texto or "") + " " + (nombre_pdf or "")
    m = re.search(r"oficio\s*(?:n[o°.]+\s*)?(\d{2,5})", t, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r"of\s*n[o°.]?\s*(\d{2,5})", _plano(nombre_pdf), re.IGNORECASE)
    return m.group(1) if m else ""


def _es_respuesta_oficio(nombre_pdf: str, texto: str) -> bool:
    t = _plano((texto or "")[:4000])
    n_sep = _plano(re.sub(r"([a-záéíóúñ])([A-ZÁÉÍÓÚÑ])", r"\1 \2", nombre_pdf or ""))
    if "respuesta" in n_sep:
        return True
    if re.search(r"inscripci[oó]n.{0,40}embargo", t) and re.search(
        r"respuesta a|adjunto respuesta", t
    ):
        return True
    return bool(
        re.search(r"respuesta a(?:\s+\w+){0,4}\s+oficio", t)
        or re.search(r"nos permitimos confirmar|en atencion (?:a |al |del )?oficio", t)
        or (
            re.search(r"referencia\s+oficio\s*n", t)
            and re.search(r"nos permitimos informar|no se inscribio|se inscribio la medida", t)
        )
    )


def _es_atiende_requerimiento(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:3000])
    if "atiende" in n and "requer" in n:
        return True
    return bool(
        re.search(
            r"atiende (?:el |al )?requerimiento|en atencion (?:del|al) requerimiento|"
            r"doy cumplimiento al requerimiento",
            t,
        )
    )


_FORMAS_TERMINACION: tuple[tuple[str, str], ...] = (
    ("PROCESO POR DESISTIMIENTO TÁCITO", r"desistimiento tacito"),
    (
        "DESISTIMIENTO DE LAS PRETENSIONES",
        r"desistimiento de las pretensiones|desistir de las pretensiones",
    ),
    ("RETIRO DE LA DEMANDA", r"retiro de la demanda|retirad[oa] la demanda"),
    (
        "PAGO DE LA OBLIGACIÓN",
        r"pago de la obligacion|pago total|terminacion por pago|"
        r"finalizacion.{0,24}por pago|finalice el proceso",
    ),
    ("TRANSACCIÓN", r"termin\w.{0,40}transaccion|transaccion.{0,40}termin"),
    ("CONCILIACIÓN", r"termin\w.{0,40}conciliacion|conciliacion.{0,40}termin"),
)


def _oracion_desde(texto: str, patron: str, *, max_chars: int = 900) -> str:
    """Toma la oración desde el pedido, aunque el PDF la parta en varias líneas."""
    plano = re.sub(r"\s+", " ", texto or "").strip()
    m = re.search(patron, plano, re.I)
    if not m:
        return ""
    tramo = plano[m.start() :]
    cierre = re.search(r"[.;](?:\s|$)", tramo)
    if cierre:
        tramo = tramo[: cierre.start() + 1]
    return recortar_en_limite(tramo.strip(), max_chars)


def _forma_terminacion(texto: str) -> str:
    """Modo en que se acaban las pretensiones. El archivo no es uno de ellos."""
    p = _plano(texto or "")
    for nombre, patron in _FORMAS_TERMINACION:
        if re.search(patron, p):
            return nombre
    return ""


def _es_solicitud_terminacion(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano(texto or "")
    if _forma_terminacion(t) or _forma_terminacion(n):
        return True
    if re.search(r"terminacion", n) and not re.search(
        r"levantamiento de (?:la|las) medidas?", t
    ):
        return True
    return False


def _es_solicitud_levantamiento(nombre_pdf: str, texto: str) -> bool:
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if "levantamiento" in n and not re.search(r"\bauto\b", n):
        return True
    return bool(
        re.search(
            r"solicitud de levantamiento|se levante la medida|levantar la medida|"
            r"levantamiento de las medidas",
            t,
        )
    )


def _es_solicitud_medida(nombre_pdf: str, texto: str) -> bool:
    if _es_solicitud_terminacion(nombre_pdf, texto) or _es_solicitud_levantamiento(
        nombre_pdf, texto
    ):
        return False
    if _texto_ilegible(texto or ""):
        return False
    n = _plano(nombre_pdf or "")
    t = _plano((texto or "")[:3500])
    if "medida" in n and "cautelar" in n:
        return True
    return bool(re.search(r"decretar las medidas cautelares|solicito.{0,40}medida cautelar", t))


def _es_librar_oficio_no_mandamiento(cuerpo: str) -> bool:
    """«Líbrense los oficios» como numeral propio, no un decreto que también oficia."""
    p = _plano(cuerpo)
    if "mandamiento" in p:
        return False
    if re.search(r"\b(?:decretar?|embargo|medida cautelar|secuestro)\b", p[:45]):
        return False
    return bool(
        re.search(
            r"^(?:\d+\s*)?(?:cuarto[:.\s]+)?(?:por secretaria\s+)?"
            r"libr(?:ar|e|ese|ense)\s+(?:el |los |las )?(?:oficio|oficios)\b",
            p,
        )
    )


def _es_numeral_decreta_medida(cuerpo: str) -> bool:
    """El numeral describe el embargo/medida; no LIMITAR ni oficios de trámite."""
    p = _plano(cuerpo)
    cabeza = p[:90]
    if re.search(
        r"se limita|limitense|limitar las cautelas|"
        r"se resolvera sobre las restantes|antes de decretar|previo a decretar|"
        r"decretar la terminacion",
        cabeza,
    ):
        return False
    if re.match(r"(?:por secretaria )?(?:librar?\s+oficio|oficiar|oficiese)\b", p):
        return False
    return bool(
        re.search(
            r"^(?:decretar?\s+)?(?:el |la |las )?(?:embargo|medida cautelar)",
            p,
        )
    )


_RE_ITEM_MEDIDA = re.compile(
    r"(?:^|\n)\s*(?:"
    r"El embargo\b|"
    r"(?:el\s+)?embargo y (?:posterior )?secuestro|"
    r"embargo de (?:dineros|salarios?|cuentas)|"
    r"embargo del salario|"
    r"Se decrete y practique el embargo|"
    r"Decretar el embargo|"
    r"(?:PRIMERO|SEGUNDO|TERCERO|CUARTO|QUINTO)\s*[.:\-–]+\s*-?\s*(?:Se decrete|Decretar)"
    r")",
    re.IGNORECASE,
)
_RE_FMI_SOLICITADA = re.compile(
    r"Matr[íi]cula Inmobiliaria\s*:\s*(\d{2,4})\s*-\s*(\d{3,7})",
    re.IGNORECASE,
)
def _recorte_denuncia_medida(texto: str) -> str:
    """La solicitud empieza en el bien denunciado, no en el membrete del abogado."""
    t = texto or ""
    bien = re.search(
        r"(?:entidad bancaria\s*:|matr[ií]cula inmobiliaria\s*:|"
        r"placas?\s*(?:n[o°.]+\s*)?[A-Z]{3}\s?\d{2,3}[A-Z]?)",
        t,
        re.IGNORECASE,
    )
    if bien and bien.start() > 40:
        return t[bien.start() :]
    pedido = re.search(
        r"solicito\s+a\s+(?:su\s+)?despacho\s+decretar|"
        r"decretar el embargo|"
        r"se decrete y practique el embargo",
        t,
        re.IGNORECASE,
    )
    if pedido and pedido.start() > 40:
        return t[pedido.start() :]
    return t


_RE_CORTE_MEDIDA = re.compile(
    r"(?:^|\n)\s*(?:Me reservo|Fundo mi petici|Al Se[nñ]or Juez|Atentamente|"
    r"Comedidamente solicito|Del despacho|III\.\s*FUNDAMENTOS)",
    re.IGNORECASE,
)


def _partir_medidas_solicitadas(texto: str) -> list[tuple[str, str]]:
    t = texto or ""
    fmis = list(_RE_FMI_SOLICITADA.finditer(t))
    if len(fmis) >= 2:
        return [
            (
                str(i + 1),
                "embargo y secuestro del inmueble identificado con matrícula "
                f"inmobiliaria {m.group(1)}-{m.group(2)}",
            )
            for i, m in enumerate(fmis)
        ]
    marcas = list(_RE_ITEM_MEDIDA.finditer(t))
    corte = _RE_CORTE_MEDIDA.search(t)
    if not marcas:
        cuerpo = _recorte_denuncia_medida(t)
        corte = _RE_CORTE_MEDIDA.search(cuerpo)
        if corte:
            cuerpo = cuerpo[: corte.start()].strip()
        else:
            cuerpo = cuerpo.strip()
        if _texto_ilegible(cuerpo):
            return []
        return [("1", cuerpo[:500])] if len(cuerpo) >= 20 else []
    out: list[tuple[str, str]] = []
    for i, m in enumerate(marcas):
        if i + 1 < len(marcas):
            fin = marcas[i + 1].start()
        elif corte and corte.start() > m.start():
            fin = corte.start()
        else:
            fin = min(len(t), m.start() + 500)
        item = re.sub(r"\s+", " ", t[m.start() : fin]).strip()
        if len(item) >= 20:
            out.append((str(i + 1), item[:500]))
    return out


def identificar_verbos(
    tipo_documento: str,
    texto: str,
    *,
    nombre_pdf: str = "",
    usar_llm: bool = True,
    engine: Any = None,
    model: Optional[str] = None,
    ollama_url: Optional[str] = None,
) -> list[IdentificacionVerbo]:
    tipo = (tipo_documento or "").strip().upper()
    if not tipo and nombre_pdf:
        tipo = identificar_documento(nombre_pdf, texto or "").tipo
    if tipo == ANEXO or not tipo:
        return []
    if tipo == AUTO and _es_auto_mandamiento(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        hits_m = _verbos_mandamiento(texto, cat)
        if hits_m:
            return hits_m

    if tipo == AUTO and _es_inadmision(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "INADMITE"), _verbo(14, "INADMITE"))
        hits_i = [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "INADMITE",
                metodo=FUENTE_FIJO,
            )
        ]
        extra = _regex_por_numerales(cuerpo_resuelve(texto) or texto, cat)
        for h in extra:
            if h.verbo in {"INADMITE", "NOTIFICA"}:
                continue
            if h.verbo == "CONCEDE" and _falso_positivo_verbo(h.verbo, h.fragmento or ""):
                continue
            hits_i.append(h)
        return hits_i

    if tipo == OFICIO and _es_respuesta_oficio(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "RESPONDE"), _verbo(33, "RESPONDE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:1600],
                numeral=_num_oficio(texto, nombre_pdf),
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == OFICIO:
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "ORDENA"), _verbo(18, "ORDENA"))
        if re.search(r"embargo|medida cautelar|librese oficio|se dispuso", _plano(texto or "")):
            return [
                IdentificacionVerbo(
                    v.nombre,
                    v.id,
                    FUENTE_FIJO,
                    (texto or "")[:1600],
                    numeral=_num_oficio(texto, nombre_pdf),
                    metodo=FUENTE_FIJO,
                )
            ]
        return []

    if tipo == MEMORIAL and _es_atiende_requerimiento(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "APORTA"), _verbo(37, "APORTA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:600],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _remite_link_expediente(texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "CUMPLE"), _verbo(41, "CUMPLE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "envío del enlace del expediente",
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_cumple_notificacion(nombre_pdf, texto) and not re.search(
        r"solicito\s+(?:se\s+)?(?:decrete|declare)\s+(?:la\s+)?terminacion|"
        r"terminacion\s+del\s+proceso\s+por\s+desistimiento",
        _plano(texto or ""),
    ):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "CUMPLE"), _verbo(41, "CUMPLE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:1200],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and (
        _es_solicitud_terminacion(nombre_pdf, texto)
        or _es_solicitud_levantamiento(nombre_pdf, texto)
    ):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SOLICITA"), _verbo(39, "SOLICITA"))
        pedidos: list[IdentificacionVerbo] = []
        if _es_solicitud_terminacion(nombre_pdf, texto):
            forma = _forma_terminacion(texto or "")
            cuerpo = _oracion_desde(
                texto or "",
                r"(?:finalizaci[oó]n|terminaci[oó]n|pago de la obligaci[oó]n|"
                r"retiro de la demanda|desistimiento de las pretensiones|"
                r"desistir de las pretensiones)",
            ) or forma or "TERMINACIÓN"
            if forma and _plano(forma) not in _plano(cuerpo):
                cuerpo = f"{forma}. {cuerpo}"
            pedidos.append(
                IdentificacionVerbo(
                    v.nombre,
                    v.id,
                    FUENTE_FIJO,
                    cuerpo,
                    numeral="1",
                    metodo=FUENTE_FIJO,
                )
            )
        if _es_solicitud_levantamiento(nombre_pdf, texto):
            cuerpo_lev = _oracion_desde(
                texto or "",
                r"(?:solicitud de levantamiento|levantamiento de las medidas)",
            ) or "LEVANTAMIENTO DE MEDIDA"
            pedidos.append(
                IdentificacionVerbo(
                    v.nombre,
                    v.id,
                    FUENTE_FIJO,
                    cuerpo_lev,
                    numeral="2",
                    metodo=FUENTE_FIJO,
                )
            )
        if pedidos:
            return pedidos

    if tipo == MEMORIAL and _es_subsanacion(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SUBSANA"), _verbo(38, "SUBSANA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "SUBSANA",
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and re.search(
        r"solicitud de nulidad|solicito la nulidad",
        _plano((texto or "")[:2500]),
    ):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SOLICITA"), _verbo(39, "SOLICITA"))
        cuerpo_nul = _oracion_desde(
            texto or "",
            r"(?:solicitud de nulidad|solicito la nulidad)",
        ) or "NULIDAD"
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                cuerpo_nul,
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_solicitud_medida(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SOLICITA"), _verbo(39, "SOLICITA"))
        items = _partir_medidas_solicitadas(texto)
        if not items:
            items = [("1", (texto or "")[:400])]
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                frag,
                numeral=et,
                metodo=FUENTE_FIJO,
            )
            for et, frag in items
        ]

    if tipo == MEMORIAL and re.search(
        r"elaboracion.{0,60}oficio", _plano((nombre_pdf or "") + " " + (texto or "")[:900])
    ):
        return []

    if tipo == MEMORIAL and _es_respuesta_oficio(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "RESPONDE"), _verbo(33, "RESPONDE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:1600],
                numeral=_num_oficio(texto, nombre_pdf),
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_impulso_procesal(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SOLICITA"), _verbo(39, "SOLICITA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "IMPULSO PROCESAL",
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_sustitucion_poder(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "SOLICITA"), _verbo(39, "SOLICITA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "SUSTITUCIÓN DE PODER",
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_interpone_recurso(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "INTERPONE"), _verbo(40, "INTERPONE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:500],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_aporta_liquidacion(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "APORTA"), _verbo(37, "APORTA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:500],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_aporta_soporte(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "APORTA"), _verbo(37, "APORTA"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:1600],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_descorre_traslado(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "DESCORRE"), _verbo(35, "DESCORRE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:500],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == MEMORIAL and _es_cumple_notificacion(nombre_pdf, texto):
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "CUMPLE"), _verbo(41, "CUMPLE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                (texto or "")[:800],
                metodo=FUENTE_FIJO,
            )
        ]

    if tipo == CONSTANCIA:
        fijo_c = _verbo_fijo_constancia(nombre_pdf, texto)
        if fijo_c:
            cat = catalogo_tipo(tipo, engine)
            ids_fijo = {"HACE": 28, "CUMPLE": 41, "CORRE": 11, "COTEJA": 25}
            v = next((x for x in cat if x.nombre == fijo_c), _verbo(ids_fijo.get(fijo_c, 28), fijo_c))
            return [
                IdentificacionVerbo(
                    v.nombre,
                    v.id,
                    FUENTE_FIJO,
                    (texto or "")[:800],
                    metodo=FUENTE_FIJO,
                )
            ]

    if tipo in {DEMANDA, REFORMA}:
        if _texto_ilegible(texto):
            return []
        cat = catalogo_tipo(tipo, engine)
        v = next((x for x in cat if x.nombre == "PRETENDE"), _verbo(24, "PRETENDE"))
        return [
            IdentificacionVerbo(
                v.nombre,
                v.id,
                FUENTE_FIJO,
                "PRETENDE",
                metodo=FUENTE_FIJO,
            )
        ]

    ventana = _ventana(tipo, texto)
    catalogo = catalogo_tipo(tipo, engine)
    partes = (
        _partir_numerales(ventana)
        if tipo in {AUTO, SENTENCIA, MEMORIAL}
        else [("", ventana)]
    )

    if tipo in {AUTO, SENTENCIA, MEMORIAL}:
        hits = _regex_por_numerales(ventana, catalogo)
        if not hits:
            hits = _filtrar_complementos(_buscar_regex(ventana, catalogo), catalogo)
    else:
        hits = _filtrar_complementos(_buscar_regex(ventana, catalogo), catalogo)
    hits = [h for h in hits if not _falso_positivo_verbo(h.verbo, h.fragmento or "")]

    if usar_llm and not _regex_cubre_numerales(hits, partes):
        llm = _llm_verbos(
            tipo,
            ventana,
            catalogo,
            model=model,
            ollama_url=ollama_url,
            sugeridos=hits,
            numerales=partes,
        )
        if llm:
            fused = _fusionar_verbos_llm(hits, llm)
            permitidos = {v.id for v in catalogo}
            fused = [
                h
                for h in fused
                if h.verbo_id in permitidos
                and not _falso_positivo_verbo(h.verbo, h.fragmento or "")
            ]
            if tipo in {DEMANDA, REFORMA}:
                return _filtrar_complementos(fused, catalogo)
            if tipo in {AUTO, SENTENCIA}:
                fused = _agregar_cierre_proceso(fused, ventana, catalogo)
            if tipo == AUTO:
                fused = _agregar_reconoce_preambulo(fused, texto, catalogo)
            return fused
    if tipo in {AUTO, SENTENCIA}:
        hits = _agregar_cierre_proceso(hits, ventana, catalogo)
    if tipo == AUTO:
        hits = _agregar_reconoce_preambulo(hits, texto, catalogo)
    return hits


def _agregar_cierre_proceso(
    hits: list[IdentificacionVerbo],
    texto: str,
    catalogo: Sequence[VerboCatalogo],
) -> list[IdentificacionVerbo]:
    """Una misma providencia puede terminar, levantar y archivar en un solo párrafo."""
    if not texto:
        return hits
    tienen = {h.verbo for h in hits}
    out = list(hits)
    for h in _buscar_regex(texto, catalogo):
        if h.verbo not in {"TERMINA", "LEVANTA", "ARCHIVA"} or h.verbo in tienen:
            continue
        if _falso_positivo_verbo(h.verbo, h.fragmento or texto):
            continue
        out.append(h)
        tienen.add(h.verbo)
    return out


def _agregar_reconoce_preambulo(
    hits: list[IdentificacionVerbo],
    texto: str,
    catalogo: Sequence[VerboCatalogo],
) -> list[IdentificacionVerbo]:
    """«Se reconoce personería» en la motiva, antes del RESUELVE."""
    if any(h.verbo == "RECONOCE" for h in hits):
        return hits
    upper = (texto or "").upper()
    idx = upper.find("RESUELVE")
    if idx < 30:
        idx = upper.find("DISPONE")
    if idx < 30:
        return hits
    pre = re.sub(r"\s+", " ", (texto or "")[:idx])
    if re.search(r"no se reconoce|abstenerse de reconoc", pre, re.I):
        return hits
    m = re.search(r"se reconoce personería.{0,220}", pre, re.I)
    if not m:
        return hits
    cat = next((v for v in catalogo if v.nombre == "RECONOCE"), None) or _verbo(46, "RECONOCE")
    frase = re.sub(r"\s+", " ", m.group(0)).strip()
    return [
        *hits,
        IdentificacionVerbo(
            cat.nombre,
            cat.id,
            FUENTE_REGEX,
            frase[:400],
            metodo=FUENTE_REGEX,
        ),
    ]


def evaluar_muestras(
    muestras_dir: Path,
    *,
    usar_llm: bool = True,
) -> int:
    from expediente_md import parsear_expediente_md

    archivos = sorted(muestras_dir.glob("*.json"))
    if not archivos:
        print(f"No hay JSON en {muestras_dir}")
        return 1

    cargar_catalogo()
    ok_docs = 0
    total_docs = 0
    fallos: list[str] = []

    for path in archivos:
        data = json.loads(path.read_text(encoding="utf-8"))
        rad = data.get("radicado") or path.stem
        try:
            md_path = _buscar_md(rad, path)
        except FileNotFoundError as exc:
            print(f"{path.name}: {exc}")
            continue
        docs = {d.nombre: d for d in parsear_expediente_md(md_path.read_text(encoding="utf-8"))}
        por_doc: dict[tuple[str, str], dict[str, Any]] = {}
        for fila in data.get("anotaciones") or []:
            nombre = fila.get("documento_nombre") or ""
            tipo = (fila.get("tipo_documento") or "").strip().upper()
            verbo = (fila.get("verbo") or "").strip().upper()
            if not nombre or tipo == ANEXO:
                continue
            bucket = por_doc.setdefault((nombre, tipo), {"verbos": set()})
            if verbo:
                bucket["verbos"].add(verbo)

        print(f"\n=== {path.name} ===")
        for (nombre, tipo), meta in por_doc.items():
            total_docs += 1
            doc = docs.get(nombre)
            if doc is None:
                stem = Path(nombre).name
                doc = next((d for d in docs.values() if Path(d.nombre).name == stem), None)
            if doc is None:
                print(f"  {nombre}: no está en el markdown")
                fallos.append(f"{rad}/{nombre}: ausente")
                continue
            pred = identificar_verbos(
                tipo,
                _texto_doc(doc),
                nombre_pdf=nombre,
                usar_llm=usar_llm,
            )
            pred_set = {p.verbo for p in pred if p.verbo}
            gold = meta["verbos"]
            faltan = gold - pred_set
            extra = pred_set - gold
            coincide = not faltan
            marca = "OK" if coincide else "DIFF"
            if coincide:
                ok_docs += 1
            else:
                fallos.append(f"{rad}/{nombre} [{tipo}]: gold={sorted(gold)} pred={sorted(pred_set)}")
            fuente = pred[0].fuente if pred else FUENTE_VACIO
            extra_txt = f" extra={sorted(extra)}" if extra else ""
            print(
                f"  {marca} {nombre} [{tipo}] fuente={fuente} "
                f"gold={sorted(gold)} pred={sorted(pred_set)}{extra_txt}"
            )

    print(f"\nDocumentos: {ok_docs}/{total_docs} coinciden en el conjunto de verbos")
    if fallos:
        print("Diferencias:")
        for f in fallos:
            print(f"  - {f}")
    return 0 if ok_docs == total_docs and total_docs else 1


def _cli(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Identifica verbos SVP por tipo de documento.")
    parser.add_argument("--tipo", default="", help="AUTO, SENTENCIA, MEMORIAL, DEMANDA, …")
    parser.add_argument("--file", type=Path, help="Markdown o texto de un documento")
    parser.add_argument("--texto", default="")
    parser.add_argument("--muestras", nargs="?", const=True, default=False, help="Evalúa muestras_manuales/*.json")
    parser.add_argument("--sin-llm", action="store_true")
    args = parser.parse_args(argv)

    if args.muestras is not False:
        carpeta = Path(args.muestras) if isinstance(args.muestras, str) else Path(__file__).parent / "muestras_manuales"
        return evaluar_muestras(carpeta, usar_llm=not args.sin_llm)

    texto = args.texto
    nombre = ""
    if args.file:
        texto = args.file.read_text(encoding="utf-8", errors="replace")
        nombre = args.file.name
    if not texto.strip():
        parser.error("Pase --file, --texto o --muestras")
    tipo = args.tipo or identificar_documento(nombre, texto).tipo
    hits = identificar_verbos(tipo, texto, nombre_pdf=nombre, usar_llm=not args.sin_llm)
    if not hits:
        print(f"tipo={tipo} verbo=(ninguno)")
        return 1
    for h in hits:
        extra = f" numeral={h.numeral}" if h.numeral else ""
        print(f"tipo={tipo} verbo={h.verbo} id={h.verbo_id} fuente={h.fuente}{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli())
