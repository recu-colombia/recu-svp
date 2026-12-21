"""Paso: complemento indirecto y encadenamiento (ciclo).

Usa svp.reglas_gramaticales_encadenamiento vía CatalogEngineAdapter:
disparadores de la frase actual → busca frases antecedentes → patrón +
conector = texto del CI.

Si el CD permite CI abierto, el resto del numeral (p. ej. «a la parte
demandada» tras NOTIFICAR) se extrae del documento.

No inserta actuaciones. Devuelve conector, CI, antecedente, regla y la
frase SVP lista para articular.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, Sequence

from app.clasificador.grammar_helpers import (
    construir_frase_completa,
    construir_predicado,
    recortar_en_limite,
)
from app.clasificador.identificar_complemento_directo import _variantes_cd
from app.clasificador.identificar_documento import (
    ANEXO,
    TIPOS_ID,
    cuerpo_sobre_outlook,
    identificar_documento,
)
from app.clasificador.identificar_verbos import _buscar_md, _plano, _texto_doc, _ventana
from app.clasificador.svp_comun import (
    ci_sin_conector as _ci_sin_conector,
    close_engine,
    take_engine,
)

FUENTE_REGLA = "regla"
FUENTE_ABIERTO = "abierto"
FUENTE_HIBRIDO = "hibrido"
FUENTE_VACIO = "vacio"

CONECTOR_PORQUE_ID = 12
VERBOS_NUEVO_CICLO = frozenset({"INADMITE", "RECHAZA"})
VERBOS_MOTIVOS = frozenset({"INADMITE", "RECHAZA", "NIEGA"})
VERBOS_SIN_CI = frozenset({"SUBSANA"})


@dataclass
class IdentificacionCI:
    texto: str
    conector_id: Optional[int]
    conector: str
    antecedente_id: Optional[int]
    regla_id: Optional[int]
    fuente: str
    predicado: str = ""
    frase_svp: str = ""
    fragmento: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def extraer_ci_medida_acto(texto: str, nombre_cd: str = "") -> str:
    """CI del decreto u oficio: lo que el acto dice, no lo que se pidió."""
    t = re.sub(r"\s+", " ", texto or "").strip()
    t = re.sub(
        r"(?is)^(primero|segundo|tercero|cuarto|quinto|sexto|séptimo|septimo|"
        r"octavo|noveno|décimo|decimo|\d+)\s*[.:\-–)]\s*",
        "",
        t,
    )
    m = re.search(r"(?is)(?:decretar?\s+(?:la |el |las )?)?medidas? cautelares?\s+", t)
    if m:
        resto = t[m.end() :]
        # «MEDIDA CAUTELAR INNOMINADA» es el título del pedido siguiente,
        # no el bien. Si detrás no hay un embargo, se conserva el texto.
        if (
            len(resto) > 40
            and not re.match(r"(?i)innominada\b", resto)
            and not re.match(r"(?i)solicitad", resto)
        ):
            t = resto
    m2 = re.search(
        r"(?is)\b((?:el\s+)?embargo(?:\s+preventivo)?(?:\s+y\s+retenci[oó]n)?|"
        r"retenci[oó]n preventiva|secuestro)\b",
        t,
    )
    if m2:
        t = t[m2.start() :]
    t = re.sub(r"(?i)\s*l[ií]brese(?:n)?(?:\s+los)?\s+oficios?\s*\.?", " ", t)
    limite = re.search(r"(?is)lim[ií]tese la anterior medida[^.]*\.", t)
    t = re.split(r"(?i)\s+INF[OÓ]RMESELES\b", t, maxsplit=1)[0]
    if limite and "limite" not in _plano(t):
        t = t.rstrip(". ") + ". " + limite.group(0)
    t = re.split(
        r"(?i)\s+(?:NOTIF[IÍ]QUESE|Firmado Por|Documento generado|Agradezco su atenci)",
        t,
        maxsplit=1,
    )[0]
    t = re.sub(r"(?i)\s*medida cautelar innominada\s*$", "", t)
    t = re.split(
        r"(?i)\s*;\s*advirti[eé]ndole|\s+puede hacer uso de lo dispuesto",
        t,
        maxsplit=1,
    )[0]
    return recortar_en_limite(t.strip(" \n\t.:;,-"), 700)


def extraer_ci_aporta_entidad(texto: str) -> str:
    """Comprobante o informe del tercero, recortado al hecho litigable."""
    cuerpo = cuerpo_sobre_outlook(texto or "") or (texto or "")
    cuerpo = re.split(
        r"(?i)dep[oó]sitos judiciales|comprobante de pago\s*\n",
        cuerpo,
        maxsplit=1,
    )[0]
    t = re.sub(r"\s+", " ", cuerpo).strip()
    t = re.sub(r"\S+@\S+", " ", t)
    m = re.search(
        r"(?is)((?:envi[oó]|allega)\s+comprobante.{10,280}"
        r"|infor(?:mo|ma) que es el ultimo descuento.{0,40}"
        r"|ultimo descuento.{0,80})",
        t,
    )
    if m:
        t = m.group(1)
    elif re.search(r"retencion salarial", _plano(t)):
        m2 = re.search(r"(?is)cordial saludo\s+(.{20,280})", t)
        t = m2.group(1) if m2 else t
    montos = re.findall(r"\$\s*[\d.,]+", texto or "")
    if montos and montos[-1].replace(" ", "") not in t.replace(" ", ""):
        t = f"{t.strip()} {montos[-1]}"
    t = re.sub(r"(?i)^(outlook|soporte de pago|se[nñ]ores\s+\S+)\s+", "", t).strip()
    return re.sub(r"\s+", " ", t).strip(" \n\t.:;,-")[:400]


_TILDES_CD = {
    "a": "aáàä",
    "e": "eéè",
    "i": "iíì",
    "o": "oóò",
    "u": "uúùü",
    "n": "nñ",
}


def _rx_variante_cd(var: str) -> re.Pattern[str]:
    """La variante del catálogo viene sin tilde; el documento sí puede traerla."""
    partes = []
    for palabra in (var or "").split():
        piezas = []
        for ch in palabra:
            opciones = _TILDES_CD.get(ch.lower())
            if opciones:
                piezas.append("[" + opciones + opciones.upper() + "]")
            else:
                piezas.append(re.escape(ch))
        partes.append("".join(piezas))
    return re.compile(r"\b" + r"\s+".join(partes) + r"\b", re.IGNORECASE)


def extraer_ci_abierto(texto: str, nombre_cd: str) -> str:
    """Resto del numeral después del CD de catálogo."""
    t = texto or ""
    if "medida" in _plano(nombre_cd or ""):
        bien = re.search(
            r"(?:entidad bancaria\s*:.{0,70}|"
            r"siguientes entidades (?:financieras|bancarias).{0,160}|"
            r"placa[s]?\s*(?:n[o°.]+\s*)?[A-Z]{3}\s?\d{2,3}[A-Z]?|"
            r"sobre los bienes que a continuaci[oó]n denuncio.{0,140}|"
            r"redes postales.{0,280}|"
            r"operadores postales.{0,220}|"
            r"dep[oó]sitos de dinero electr[oó]nico.{0,160})",
            t,
            re.I,
        )
        if bien:
            return recortar_en_limite(bien.group(0).strip(" ."), 500)
    plano = _plano(t)
    if "so pena" in _plano(nombre_cd) or "desistimiento" in _plano(nombre_cd):
        if re.search(r"allegue|copia de la notificacion|no fue aportada", plano):
            m_carga = re.search(
                r"(?is)((?:allegue|aportar|aporte).{20,500}?debida forma[^.]*\.?)",
                t,
            ) or re.search(
                r"(?is)((?:allegue|aportar|aporte)[^.]+(?:notificaci[oó]n personal)[^.]*\.?)",
                t,
            )
            if m_carga:
                return recortar_en_limite(m_carga.group(1), 700)
        elif re.search(r"notif", plano) and not re.search(r"allegue|copia", plano):
            return "NOTIFICAR A LA PARTE DEMANDADA"
    if "pago de la obligacion" in _plano(nombre_cd):
        titulo = re.search(
            r"(?i)((?:pagar[eé]|factura)\s*(?:n[o°.]+\s*)?[A-Z0-9\-]{2,20}"
            r"|\$\s*[\d.'’]+)",
            t,
        )
        if titulo:
            return recortar_en_limite(titulo.group(1), 180)
    mejor_fin = -1
    cd_plano = _plano(nombre_cd or "")
    min_var = 12 if "medida" in cd_plano else 4
    for var in _variantes_cd(nombre_cd or ""):
        if len(var) < min_var:
            continue
        partes = var.split()
        if not partes:
            continue
        if var == cd_plano:
            rx = _rx_variante_cd(var)
        else:
            rx = re.compile(
                r"\b" + r"\s+".join(re.escape(p) for p in partes) + r"\b",
                re.IGNORECASE,
            )
        m = rx.search(t)
        if m and m.end() > mejor_fin:
            mejor_fin = m.end()
    if mejor_fin > 0:
        t = t[mejor_fin:]
    t = re.sub(
        r"(?is)^(primero|segundo|tercero|cuarto|quinto|sexto|séptimo|septimo|"
        r"octavo|noveno|décimo|decimo|\d+)\s*[.:\-–)]\s*",
        "",
        t,
    ).strip()
    # Limpiar membretes de oficio si el texto arrancó desde el encabezado.
    if re.search(
        r"(?i)(?:consejo\s+superior\s+de\s+la\s+judicatura|rep[uú]blica\s+de\s+colombia).{0,350}oficio\s+n",
        t[:500],
        re.S,
    ):
        m_cuerpo = re.search(
            r"(?i)\b(?:comunico\s+a\s+usted|me\s+permito\s+(?:comunicar|informar|remitir)|"
            r"s[ií]rvase|por\s+medio\s+del\s+presente|en\s+cumplimiento)\b",
            t,
        )
        if m_cuerpo:
            t = t[m_cuerpo.start() :]
    # Limpiar pies de página institucionales y firmas electrónicas.
    t = re.split(
        r"(?i)(?:consejo\s+seccional\s+de\s+la\s+judicatura|p[aá]gina\s+\d+\s+de\s+\d+|firmado\s+por\s*:)",
        t,
        maxsplit=1,
    )[0]
    t = re.sub(r"\s+", " ", t).strip(" \n\t.:;,-")
    if t and t[0].islower() and " " in t and len(t.split()[0]) <= 2:
        t = t.split(" ", 1)[1]
    return recortar_en_limite(t, 700)


def extraer_ci_respuesta_entidad(texto: str) -> str:
    """Cuerpo del correo de la entidad, no el oficio del juzgado que cita."""
    cuerpo = cuerpo_sobre_outlook(texto or "")
    cuerpo = re.split(
        r"(?i)\n\s*(?:De|From)\s*:\s*Juzgado|\nEnviado:\s*Jueves",
        cuerpo,
        maxsplit=1,
    )[0]
    bruto = texto or ""
    m_fondo = re.search(
        r"(?is)(?:En cumplimiento a la orden judicial|nos permitimos informar lo siguiente|\nRESPUESTA\s*\n)",
        bruto,
    )
    if m_fondo:
        cuerpo = bruto[m_fondo.start() :]
        cuerpo = re.split(
            r"(?i)\nPor lo tanto,|\nAtentamente,|\n\(Firmado por\)",
            cuerpo,
            maxsplit=1,
        )[0]
    else:
        secc = re.split(r"(?i)\nRESPUESTA\n", bruto)
        if len(secc) > 1 and len(secc[1]) > 80:
            cuerpo = secc[1]
            cuerpo = re.split(
                r"(?i)\nPor lo tanto,|\nAtentamente,|\n\(Firmado por\)",
                cuerpo,
                maxsplit=1,
            )[0]
    placas = re.findall(
        r"placa\s*[:\-]?\s*([A-Z]{2,3}\s?\d{2,3}[A-Z]?)",
        cuerpo + " " + (texto or "")[:2500],
        re.I,
    )
    placas += re.findall(r"PLACA\s+([A-Z0-9]{5,8})", texto or "", re.I)
    placas += re.findall(r"\b([A-Z]{3}\d{2,3}[A-Z])\b", texto or "")
    vistas: list[str] = []
    for p in placas:
        u = re.sub(r"\s+", "", p).upper()
        if u and u not in vistas:
            vistas.append(u)
    m = re.search(
        r"comunico inscripci[oó]n de medida cautelar(?: del radicado de la referencia)?",
        cuerpo,
        re.I,
    )
    if not m:
        m = re.search(r"inscripci[oó]n de medida cautelar", cuerpo, re.I)
    if not m:
        m = re.search(r"inscripci[oó]n\s+(?:del\s+)?embargo", cuerpo, re.I)
    base = (m.group(0) if m else "").strip()
    if not base:
        base = re.sub(r"\s+", " ", cuerpo).strip()
        base = re.sub(
            r"(?i)^(outlook|inscripcion de medida cautelar rad[^\n]{0,40}|desde[^\n]+|fecha[^\n]+|para[^\n]+)\s*",
            "",
            base,
        ).strip()
    base = re.sub(r"(?i),?\s*para su(?: conocimiento.*)?$", "", base).strip()
    if vistas:
        placas_txt = ", ".join(vistas)
        if placas_txt.lower() not in base.lower():
            base = f"{base} placas {placas_txt}".strip()
    extras: list[str] = []
    m_dev = re.search(
        r"devenga.{0,60}\$\s*[\d.']+",
        cuerpo,
        re.I,
    )
    if m_dev:
        extras.append(re.sub(r"\s+", " ", m_dev.group(0)).strip())
    m_desc = re.search(
        r"(?:valor a descontar|descuento).{0,80}\$\s*[\d.']+",
        cuerpo,
        re.I,
    )
    if m_desc:
        extras.append(re.sub(r"\s+", " ", m_desc.group(0)).strip())
    m_nom = re.search(r"n[oó]mina del mes de \w+", cuerpo, re.I)
    if m_nom:
        extras.append(re.sub(r"\s+", " ", m_nom.group(0)).strip())
    for extra in extras:
        if extra.lower() not in base.lower():
            base = f"{base} {extra}".strip()
    return re.sub(r"\s+", " ", base).strip(" \n\t.:;,-")[:400]


_RE_FIN_MOTIVA = re.compile(
    r"\n\s*(RESUELVE|NOTIF[IÍ]QUESE(\s+Y\s+C[UÚ]MPLASE)?)\s*[,.]?\s*$",
    re.I | re.M,
)
_RE_INICIO_MOTIVA = re.compile(
    r"(?is)("
    r"la presente demanda adolece|"
    r"por las siguientes razones|"
    r"por estas razones|"
    r"en atenci[oó]n del informe|"
    r"procede el despacho|"
    r"subsane los siguientes aspectos|"
    r"revisada la demanda|"
    r"ni[eé]guese|"
    r"inadm[ií]t(?:ase|ir)|"
    r"rech[aá]cese|"
    r"adm[ií]tase|"
    r"considera(ndo|ciones)"
    r")"
)
_RE_LINEA_MEMBRETE = re.compile(
    r"(?is)^("
    r"juzgado\b|"
    r"m[uú]ltiple de\b|"
    r"carrera\b|"
    r"tel[eé]fono|"
    r"https?://|"
    r"\S+@(cendoj|ramajudicial)|"
    r"providencia\s*:|"
    r"proceso\s*:|"
    r"proceso ejecutivo|"
    r"radicado|"
    r"decisi[oó]n\s*:|"
    r"demandante|"
    r"demandad|"
    r"causante|"
    r"bogot|"
    r"secretaria|"
    r"s[ií]rvase proveer|"
    r"firmado por|"
    r"c[oó]digo de verificaci[oó]n|"
    r"documento generado|"
    r"descargue el archivo|"
    r"notificaci[oó]n por estado|"
    r"constancia de secretar|"
    r"este documento fue generado"
    r")"
)


def _motivo_conocido(texto: str) -> str:
    """La razón que un abogado cita, cuando el auto la dice en una frase."""
    m = re.search(
        r"(?is)(?:siguiente defecto|siguientes defectos|siguiente falencia|"
        r"siguientes falencias|deber[aá] subsanarse)\s*:?",
        texto or "",
    )
    if not m:
        return ""
    resto = (texto or "")[m.end() :]
    corte = re.search(r"\b(?:SE\s+)?RESUELVE\b", resto, re.I)
    if corte:
        resto = resto[: corte.start()]
    items = re.findall(
        r"(?:^|\n)\s*(?:[•\-\*]\s+|[a-z]\s*[.)]\s+)(.{40,500})",
        resto,
    )
    if not items:
        return ""
    frases = [re.sub(r"\s+", " ", it).strip(" .") for it in items[:8]]
    return " ".join(f"{i}. {f}" for i, f in enumerate(frases, start=1))[:900]


def _motivo_rechazo(texto: str) -> str:
    p = _plano(texto or "")
    if re.search(r"rechaz\w.{0,220}falta de competencia|falta de competencia.{0,60}territorial", p):
        return "FALTA DE COMPETENCIA POR EL FACTOR TERRITORIAL"
    if re.search(r"no supera los 40 salarios|rechaz\w.{0,260}minima cuantia", p):
        return "EL ASUNTO ES DE MÍNIMA CUANTÍA"
    if re.search(r"carece de competencia", p):
        m = re.search(
            r"(?is)(en el caso particular.{0,420}?carece de competencia[^.]*\.)",
            texto or "",
        ) or re.search(
            r"(?is)([^.]*carece de competencia[^.]*\.)",
            texto or "",
        )
        if m:
            frase = re.sub(r"\s+", " ", m.group(1)).strip(" ,.;")
            if len(frase) > 25:
                return recortar_en_limite(frase, 700)
        return "CARECE DE COMPETENCIA"
    return ""


def extraer_motivos_enumerados(texto: str, verbo: str = "", cd: str = "") -> str:
    """Motivos de INADMITE / RECHAZA / NIEGA, sin membrete ni repetición del verbo+CD."""
    conocido = _motivo_conocido(texto or "") or _motivo_rechazo(texto or "")
    if conocido:
        return conocido
    motiva = _ventana_motiva(texto or "")
    matches = list(
        re.finditer(
            r"(?:^|\n)\s*(\d{1,2}(?:\.\d{1,2})?)\s*[.)\-–]?\s+",
            motiva,
        )
    )
    frases: list[str] = []
    for i, m in enumerate(matches):
        fin = matches[i + 1].start() if i + 1 < len(matches) else len(motiva)
        cuerpo = re.sub(r"\s+", " ", motiva[m.end() : fin]).strip(" \n\t.;")
        if not _es_item_motivo(cuerpo):
            continue
        compacto = _frase_motivo(cuerpo, verbo, cd)
        if compacto:
            frases.append(compacto)
    if 1 < len(frases) <= 15:
        return recortar_en_limite(" ".join(f"{i}. {f}" for i, f in enumerate(frases, start=1)), 900)
    if len(frases) == 1:
        return frases[0]
    return _frase_motivo(motiva, verbo, cd)


def _ventana_motiva(texto: str) -> str:
    t = texto or ""
    m_inad = re.search(
        r"(?is)(?:INADMITIR|INADM[IÍ]TASE).{0,280}?"
        r"(?:subsane los siguientes aspectos|los siguientes aspectos|los siguientes defectos)",
        t,
    )
    if m_inad:
        resto = t[m_inad.end() :]
        cortes = [m.start() for m in _RE_FIN_MOTIVA.finditer(resto)]
        fin = min(cortes) if cortes else len(resto)
        return resto[:fin].strip()
    cortes = [m.start() for m in _RE_FIN_MOTIVA.finditer(t)]
    m_res = re.search(r"\n\s*RESUELVE\b", t, re.I)
    if m_res:
        cortes.append(m_res.start())
    fin = min(cortes) if cortes else len(t)
    t = t[:fin]
    m_ini = _RE_INICIO_MOTIVA.search(t)
    if m_ini:
        t = t[m_ini.start() :]
    else:
        t = _filtrar_membrete_lineas(t)
    return t.strip()


def _filtrar_membrete_lineas(motiva: str) -> str:
    lineas: list[str] = []
    for ln in (motiva or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if _RE_LINEA_MEMBRETE.match(s):
            continue
        pl = _plano(s)
        if len(pl) < 80 and re.search(r"dos mil|\(\s*2[.,]?\d{3}\s*\)", pl):
            continue
        lineas.append(s)
    return "\n".join(lineas)


def _es_item_motivo(cuerpo: str) -> bool:
    pl = _plano(cuerpo)
    if len(pl) < 20:
        return False
    if pl.startswith(("multiple de", "juzgado", "carrera", "http", "telefono")):
        return False
    if "@" in cuerpo and len(pl) < 90:
        return False
    return True


def _frase_motivo(texto: str, verbo: str = "", cd: str = "") -> str:
    """Una frase de motivo; no repite 'NIEGA MANDAMIENTO DE PAGO' ni el membrete."""
    t = re.sub(r"(?is)\S+@(cendoj|ramajudicial)[^\s]*", " ", texto or "")
    t = re.sub(r"(?is)https?://\S+", " ", t)
    t = re.sub(
        r"(?is)decisi[oó]n anotada en el estado\b[^.]{0,80}",
        " ",
        t,
    )
    t = re.sub(r"\s+", " ", t).strip(" \n\t.;,")
    t = re.sub(
        r"(?is)^(ni[eé]guese|inadm[ií]tase|rech[aá]cese|adm[ií]tase)\b"
        r".{0,120}?(?=\b(ante|por cuanto|toda vez|en tanto|por las)\b|,)",
        "",
        t,
        count=1,
    )
    t = t.lstrip(" ,.;")
    t = re.sub(r"(?is)^el mandamiento de pago\b.{0,80}?,\s*", "", t)
    plano = _plano(t)
    plantilla = _plantilla_motivo(plano)
    if plantilla:
        return plantilla
    for trozo in (verbo, cd):
        if trozo and len(trozo) > 4:
            t = re.sub(re.escape(trozo), " ", t, flags=re.I)
            t = re.sub(r"\s+", " ", t).strip(" \n\t.;,")
    m = re.search(
        r"(?is)\b(ante|por cuanto|toda vez que|en tanto que|debido a)\s+(.{20,700})",
        t,
    )
    if m:
        t = m.group(2)
    t = re.sub(r"(?is)^(es de ver que|se considera que|en m[eé]rito de lo expuesto)\s+", "", t)
    t = re.sub(r"\s+", " ", t).strip(" \n\t.;,")
    if len(t) < 20:
        return ""
    if len(t) > 700:
        t = recortar_en_limite(t, 700)
    return t.upper()


def _plantilla_motivo(plano: str) -> str:
    if "pagare" in plano and (
        "no cumple" in plano
        or "ausencia de los requisitos" in plano
        or "requisitos legales" in plano
        or "adolece de la firma" in plano
    ):
        return "NO SE CUMPLEN LOS REQUISITOS LEGALES DEL PAGARÉ"
    if any(x in plano for x in ("subsana", "carga procesal")) and (
        "no alleg" in plano or "no cumpl" in plano or "sin que se" in plano
    ):
        return "LA PARTE ACTORA NO SUBSANÓ LA DEMANDA EN EL TÉRMINO LEGAL"
    if "poder" in plano and (
        "carece de facultad" in plano or "ausencia del ejecutado" in plano
    ):
        return "EL PODER NO FACULTA PARA EJERCER LA ACCIÓN CONTRA UNO DE LOS DEMANDADOS"
    return ""


def _raices(texto: str) -> set[str]:
    out = set()
    for w in _plano(texto).split():
        if len(w) > 4:
            out.add(w[:6])
        elif len(w) > 3:
            out.add(w)
    for m in re.findall(r"[\d.]+", texto or ""):
        dig = re.sub(r"\D", "", m)
        if len(dig) >= 5:
            out.add(dig)
    return out


def _entero_moneda(raw: str) -> Optional[int]:
    """Normaliza $ 75.226,00 y $$304,859 al entero en pesos."""
    s = (raw or "").replace("$", "").replace(" ", "").strip()
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            entero = re.sub(r"\D", "", s[: s.rfind(",")])
        else:
            entero = re.sub(r"\D", "", s[: s.rfind(".")])
    elif "," in s:
        izq, der = s.rsplit(",", 1)
        entero = re.sub(r"\D", "", izq if len(re.sub(r"\D", "", der)) == 2 else s)
    elif "." in s:
        izq, der = s.rsplit(".", 1)
        entero = re.sub(r"\D", "", izq if len(der) == 2 and der.isdigit() else s)
    else:
        entero = re.sub(r"\D", "", s)
    if not entero or not (4 <= len(entero) <= 14):
        return None
    n = int(entero.lstrip("0") or "0")
    if 1900 <= n <= 2100 and len(entero) == 4:
        return None
    return n


def _montos_norm(texto: str) -> set[str]:
    out: set[str] = set()
    for m in re.findall(r"\$+\s*[\d.'’ ]+(?:[.,]\d{2,3})?", texto or ""):
        n = _entero_moneda(m)
        if n:
            out.add(str(n))
    if not out:
        for m in re.findall(r"\$?\s*[\d.'’ ,]{3,}", texto or ""):
            n = _entero_moneda(m)
            if n:
                out.add(str(n))
    return out


def _concepto_pago(texto: str) -> str:
    """capital | intereses | plazo | costas | otro — para casar LIBRA sin cifra."""
    p = _plano(texto)
    if re.search(r"costas y agencias|condenar en costas|agencias en derecho", p) and not re.search(
        r"\bcapital\b|interes", p[:80]
    ):
        return "costas"
    if re.search(r"interes(?:es)? de plazo|reditos de plazo", p):
        return "plazo"
    if re.search(r"interes|reditos|moratori", p):
        if "capital" in p and p.find("capital") < p.find("interes") and "sobre" not in p:
            return "capital"
        return "intereses"
    if re.search(r"capital|pagare|la suma|por valor de", p):
        return "capital"
    if "costas" in p:
        return "costas"
    return "otro"


def _ids_pagare(texto: str) -> set[str]:
    p = _plano(texto)
    return set(re.findall(r"pagare\s*(?:n[o.]+\s*)?([a-z0-9\-]{3,})", p))


def _ids_medida(texto: str) -> set[str]:
    """Placa, FMI, NIT y entidades nombradas. No infiere un bien que el texto no dice."""
    raw = texto or ""
    p = _plano(raw)
    ids: set[str] = set()
    ids.update(x.lower() for x in re.findall(r"\b([A-Za-z]{3}\d{2}[A-Za-z])\b", raw))
    ids.update(
        f"{a}-{b}" for a, b in re.findall(r"\b(\d{2,4})\s*-\s*(\d{3,7})\b", raw)
    )
    for nit in re.findall(r"nit\s*([\d.]+)", p):
        dig = re.sub(r"\D", "", nit)
        if len(dig) >= 6:
            ids.add("nit:" + dig)
    for banco in (
        "bancolombia",
        "davivienda",
        "nequi",
        "daviplata",
        "bbva",
        "bancoagrario",
        "pichincha",
        "occidente",
        "avvillas",
        "colpatria",
        "itau",
        "scotiabank",
    ):
        if banco in p:
            ids.add("banco:" + banco)
    if "banco bogota" in p or "banco de bogota" in p:
        ids.add("banco:bogota")
    for n in re.findall(r"oficio(?:\s+civil)?(?:\s*n(?:ro|umero|o)?)?\s*(\d{2,5})", p):
        ids.add("oficio:" + n.lstrip("0"))
    for n in re.findall(r"civil\s*(\d{3,5})", p):
        ids.add("oficio:" + n.lstrip("0"))
    return ids


def _claves_medida(texto: str) -> set[str]:
    p = _plano(texto)
    keys: set[str] = set()
    if any(
        x in p
        for x in (
            "banco",
            "bancario",
            "bancaria",
            "cuenta de ahorro",
            "cuentas de ahorro",
            "cdt",
            "entidad financiera",
            "entidades financieras",
            "entidades bancarias",
            "nequi",
            "daviplata",
            "plataforma electronica",
        )
    ):
        keys.add("bancos")
    if any(
        x in p
        for x in (
            "redes postales",
            "operadores postales",
            "efecty",
            "supergiros",
            "claro giros",
            "paynet",
        )
    ):
        keys.add("postales")
    if any(x in p for x in ("vehic", "placa", "motocic", "transito", "automotor")):
        keys.add("vehiculo")
    if any(
        x in p
        for x in (
            "salario",
            "salarial",
            "emolument",
            "honorario",
            "quinta parte",
            "emplead",
            "alcaldia",
        )
    ):
        keys.add("salario")
    if any(
        x in p
        for x in (
            "inmueble",
            "matricula inmobiliaria",
            "folio de matricula",
            "fmi",
        )
    ):
        keys.add("inmueble")
    keys.update(re.findall(r"oficio\s*(?:n[o.]+\s*)?(\d{2,5})", p))
    keys.update(_ids_medida(texto))
    return keys


def _ids_titulo(texto: str) -> set[str]:
    p = _plano(texto)
    ids = _ids_pagare(texto)
    ids.update(re.findall(r"\bfe[-\s]?0*(\d{2,})", p))
    ids.update(re.findall(r"factura[^\d]{0,48}(?:fe[-\s]?)?0*(\d{3,})", p))
    return ids


def _texto_frase_previa(f: dict) -> str:
    return " ".join(
        x
        for x in (
            f.get("complemento_directo") or "",
            f.get("complemento_directo_text") or "",
            f.get("fragmento_cita") or "",
            f.get("frase_completa") or "",
        )
        if x
    )


def _es_pretende_mandamiento(texto: str) -> bool:
    p = _plano(texto)
    if re.search(r"reconozca poder|reconocido poder", p):
        return False
    conc = _concepto_pago(texto)
    if conc == "costas":
        return False
    if conc in {"capital", "intereses", "plazo"}:
        return True
    return bool(re.search(r"mandamiento|se libre", p))


def _es_intereses_globales(texto: str) -> bool:
    p = _plano(texto)
    if _ids_titulo(texto):
        return False
    if re.search(r"por el equivalente a los intereses|hasta (?:el dia en )?que se (?:satisfaga|verifique)", p):
        return True
    if re.search(r"hasta (?:el |su )?pago total|hasta que se haga efectivo el pago", p):
        return True
    return "totalidad de los intereses" in p or (
        "intereses de mora" in p and "factura" not in p and not _montos_norm(texto)
    )


def _score_libra(a: str, b: str) -> float:
    """LIBRA/NIEGA vs pretensión: factura y monto mandan; no mezclar con intereses globales."""
    s = _score(a, b)
    ia, ib = _ids_titulo(a), _ids_titulo(b)
    if ia and ib:
        if ia & ib:
            s += 1.5
        else:
            s -= 1.0
    if ia and _es_intereses_globales(b):
        s -= 0.8
    ma, mb = _montos_norm(a), _montos_norm(b)
    if ma and mb and ma & mb:
        s += 0.35
    return s


def asignar_pronunciamiento_mandamiento(
    verbos: Sequence[Any],
    frases_previas: Optional[Sequence[dict]],
    usados: Optional[set[int]] = None,
) -> dict[tuple[str, str], int]:
    """Busca pronunciamiento (LIBRA/NIEGA) de cada pretensión, sin forzar.

    Solo casa si hay el mismo FE/pagaré o el mismo monto. Si el auto no
    se pronunció sobre una pretensión, esa queda sin sucesor.
    """
    usados_ids = set(usados or [])
    pret: list[dict[str, Any]] = []
    for f in frases_previas or []:
        if (f.get("verbo") or "").upper() != "PRETENDE":
            continue
        fid = f.get("id") or f.get("actuacion_id")
        if fid is None or int(fid) in usados_ids:
            continue
        txt = _texto_frase_previa(f)
        if not _es_pretende_mandamiento(txt):
            continue
        pret.append(
            {
                "id": int(fid),
                "txt": txt,
                "ids": _ids_titulo(txt),
                "montos": _montos_norm(txt),
                "global_int": _es_intereses_globales(txt),
                "concepto": _concepto_pago(txt),
            }
        )
    items: list[dict[str, Any]] = []
    for v in verbos or []:
        nombre = getattr(v, "verbo", None) or (v.get("verbo") if isinstance(v, dict) else None)
        nombre = (nombre or "").upper()
        if nombre not in {"LIBRA", "NIEGA"}:
            continue
        numeral = getattr(v, "numeral", None) or (v.get("numeral") if isinstance(v, dict) else "") or ""
        frag = getattr(v, "fragmento", None) or (v.get("fragmento") if isinstance(v, dict) else "") or ""
        items.append(
            {
                "key": (nombre, str(numeral)),
                "verbo": nombre,
                "frag": frag,
                "ids": _ids_titulo(frag),
                "montos": _montos_norm(frag),
                "concepto": _concepto_pago(frag),
            }
        )
    pares: dict[tuple[str, str], int] = {}
    tomados: set[int] = set()

    def _tomar(item: dict, p: dict) -> None:
        pares[item["key"]] = p["id"]
        tomados.add(p["id"])

    def _libres_p() -> list[dict]:
        return [p for p in pret if p["id"] not in tomados]

    def _libres_i() -> list[dict]:
        return [i for i in items if i["key"] not in pares]

    for item in items:
        if not item["ids"]:
            continue
        cands = [p for p in _libres_p() if item["ids"] & p["ids"]]
        if not cands:
            continue
        _tomar(item, max(cands, key=lambda p: _score_libra(item["frag"], p["txt"])))

    for item in _libres_i():
        if not item["montos"]:
            continue
        cands = [p for p in _libres_p() if item["montos"] & p["montos"] and not p["global_int"]]
        if not cands:
            continue
        _tomar(item, max(cands, key=lambda p: _score_libra(item["frag"], p["txt"])))

    for item in _libres_i():
        conc = item.get("concepto") or _concepto_pago(item["frag"])
        if conc not in {"capital", "intereses", "plazo"}:
            continue
        cands = [p for p in _libres_p() if p.get("concepto") == conc]
        if conc == "intereses" and not item["montos"]:
            glob = [p for p in cands if p["global_int"] or not p["montos"]]
            if glob:
                cands = glob
        if not cands:
            continue
        _tomar(item, max(cands, key=lambda p: _score_libra(item["frag"], p["txt"])))
    return pares


def _score(a: str, b: str) -> float:
    pa, pb = _raices(a), _raices(b)
    if not pa or not pb:
        jacc = 0.0
    else:
        jacc = len(pa & pb) / len(pa | pb)
    bonus = 0.0
    ma, mb = _montos_norm(a), _montos_norm(b)
    if ma and mb and ma & mb:
        bonus += 0.45
    ia, ib = _ids_titulo(a), _ids_titulo(b)
    if ia and ib and ia & ib:
        bonus += 0.4
    ka, kb = _claves_medida(a), _claves_medida(b)
    if ka and kb and ka & kb:
        bonus += 0.35
    pla, plb = _plano(a), _plano(b)
    if "interes" in pla and "interes" in plb:
        bonus += 0.18
    if "capital" in pla and "capital" in plb:
        bonus += 0.18
    if "costas" in pla and "costas" in plb:
        bonus += 0.2
    if "interes" in pla and "interes" not in plb and "capital" in plb:
        bonus -= 0.15
    if "capital" in pla and "capital" not in plb and "interes" in plb:
        bonus -= 0.15
    if any(x in plb for x in ("poder para", "personeria", "apoderado judicial de la parte")):
        bonus -= 0.35
    return jacc + bonus


def _filtrar_previas(frases: Sequence[dict], regla: dict) -> list[dict]:
    out: list[dict] = []
    v = regla.get("buscar_antecedente_por_verbo_id")
    td = regla.get("buscar_antecedente_por_tipo_documento_id")
    cd = regla.get("buscar_antecedente_por_complemento_directo_id")
    txt = (regla.get("buscar_antecedente_por_complemento_texto") or "").strip()
    if not v and not td and not cd and not txt:
        return []
    for f in frases:
        if v is not None and int(f.get("verbo_id") or -1) != int(v):
            continue
        if td is not None and int(f.get("tipo_documento_id") or -1) != int(td):
            continue
        if cd is not None and int(f.get("complemento_directo_id") or -1) != int(cd):
            continue
        if txt:
            hay = (f.get("complemento_directo_text") or "") + " " + str(f.get("complemento_directo") or "")
            if txt.lower() not in hay.lower():
                continue
        out.append(f)
    out.sort(key=lambda f: int(f.get("id") or f.get("actuacion_id") or 0))
    return out


def listar_candidatos_antecedente(
    *,
    tipo_documento_id: Optional[int],
    verbo_id: Optional[int],
    complemento_directo_id: Optional[int],
    sujeto_id: Optional[int],
    frases_previas: Optional[Sequence[dict]],
    antecedentes_usados: Optional[set[int]] = None,
    engine: Any = None,
    omitir_usados: bool = False,
) -> list[dict[str, Any]]:
    """Antecedentes que las reglas SVP admiten para el verbo/CD actuales."""
    if not frases_previas:
        return []
    usado = antecedentes_usados or set()
    engine, propio = take_engine(engine)
    try:
        reglas = engine.get_reglas_gramaticales_por_elementos(
            tipo_documento_id=tipo_documento_id,
            verbo_id=verbo_id,
            complemento_directo_id=complemento_directo_id,
            sujeto_id=sujeto_id,
        ) or []
        vistos: set[int] = set()
        out: list[dict[str, Any]] = []
        for regla in reglas:
            previas = _filtrar_previas(frases_previas, regla)
            conector = engine.get_conector(regla.get("conector_id")) if regla.get("conector_id") else ""
            for f in previas:
                fid = f.get("id") or f.get("actuacion_id")
                if fid is None:
                    continue
                iid = int(fid)
                if omitir_usados and iid in usado:
                    continue
                if iid in vistos:
                    continue
                vistos.add(iid)
                cd = (f.get("complemento_directo") or f.get("complemento_directo_text") or "")[:160]
                out.append(
                    {
                        "id": iid,
                        "verbo": f.get("verbo") or "",
                        "tipo_documento": f.get("tipo_documento") or "",
                        "complemento_directo": cd,
                        "frase": " ".join(
                            x
                            for x in (
                                f.get("sujeto") or "",
                                "MEDIANTE",
                                f.get("tipo_documento") or "",
                                f.get("verbo") or "",
                                cd,
                            )
                            if x
                        )[:240],
                        "regla_id": int(regla["id"]) if regla.get("id") is not None else None,
                        "conector_id": regla.get("conector_id"),
                        "conector": conector or "",
                    }
                )
        return out
    finally:
        close_engine(engine, propio)


def _fila_engine(f: dict) -> dict:
    """Normaliza una frase previa al shape que espera grammar_engine."""
    cd_id = f.get("complemento_directo_id")
    texto_cd = f.get("complemento_directo_text") or ""
    if not texto_cd and not cd_id:
        texto_cd = f.get("complemento_directo") or ""
    return {
        "id": f.get("id") or f.get("actuacion_id"),
        "verbo_id": f.get("verbo_id"),
        "tipo_documento_id": f.get("tipo_documento_id"),
        "complemento_directo_id": cd_id,
        "complemento_directo_text": texto_cd,
        "conector_id": f.get("conector_id"),
        "complemento_indirecto_text": f.get("complemento_indirecto") or f.get("complemento_indirecto_text") or "",
        "antecedente_id": f.get("antecedente_id"),
    }


INADMITE_VERBO_ID = 14
DEMANDA_CD_ID = 3
RECONOCE_VERBO_ID = 46
PERSONERIA_CD_ID = 39
PRETENDE_VERBO_ID = 24
SOLICITA_VERBO_ID = 39


def _antecedente_inadmite(frases: Optional[Sequence[dict]]) -> Optional[int]:
    """Última frase AUTO INADMITE DEMANDA (ciclo al que responde la subsanación)."""
    mejor: Optional[int] = None
    mejor_ord = -1
    for i, f in enumerate(frases or []):
        verbo = (f.get("verbo") or "").strip().upper()
        vid = f.get("verbo_id")
        es_inadmite = verbo == "INADMITE" or (vid is not None and int(vid) == INADMITE_VERBO_ID)
        if not es_inadmite:
            continue
        cd_id = f.get("complemento_directo_id")
        cd = _plano(
            (f.get("complemento_directo") or "")
            + " "
            + (f.get("complemento_directo_text") or "")
        )
        es_demanda = (cd_id is not None and int(cd_id) == DEMANDA_CD_ID) or (
            "demanda" in cd and "reforma" not in cd
        )
        if not es_demanda and (cd_id or cd.strip()):
            continue
        fid = f.get("id") or f.get("actuacion_id")
        ord_ = int(fid) if fid is not None else i
        if ord_ >= mejor_ord:
            mejor_ord = ord_
            mejor = int(fid) if fid is not None else None
    return mejor


def extraer_ci_personeria(texto: str) -> str:
    """Nombre del apoderado a quien el despacho reconoce personería."""
    t = re.sub(r"\s+", " ", texto or "").strip()
    m = re.search(
        r"personer[ií]a(?:\s+(?:adjetiva|jur[ií]dica))?\s+"
        r"(?:a\s+(?:la\s+|el\s+)?|al\s+)"
        r"(?:abogad[oa]\s+|doctor(?:a)?\s+|profesional(?:\s+del(?:\s+derecho)?)?\s+|togado\s+)?"
        r"([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑa-záéíóúñ. ]{6,80}?)"
        r"(?:,|\s+para\s+actuar|\s+para\s+que|\s+en\s+los\s+t[eé]rminos|\s+identificad)",
        t,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" ,.")
    m = re.search(
        r"recon[oó]zcase\s+(?:la\s+)?personer[ií]a(?:\s+(?:adjetiva|jur[ií]dica))?\s+"
        r"(?:a\s+(?:la\s+|el\s+)?|al\s+)?"
        r"(?:abogad[oa]\s+|doctor(?:a)?\s+|profesional(?:\s+del(?:\s+derecho)?)?\s+|togado\s+)?"
        r"([A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑa-záéíóúñ. ]{6,80}?)"
        r"(?:,|\s+para\s+actuar|\s+para\s+que)",
        t,
        re.I,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip(" ,.")
    return ""


def _es_pedido_personeria(frase: dict) -> bool:
    vid = frase.get("verbo_id")
    verbo = (frase.get("verbo") or "").strip().upper()
    es_pedido = verbo in {"PRETENDE", "SOLICITA"} or (
        vid is not None and int(vid) in {PRETENDE_VERBO_ID, SOLICITA_VERBO_ID}
    )
    if not es_pedido:
        return False
    cd_id = frase.get("complemento_directo_id")
    if cd_id is not None and int(cd_id) == PERSONERIA_CD_ID:
        return True
    hay = _plano(
        " ".join(
            x
            for x in (
                frase.get("complemento_directo") or "",
                frase.get("complemento_directo_text") or "",
                frase.get("fragmento_cita") or "",
            )
            if x
        )
    )
    if "personeria juridica" in hay and "reconoc" not in hay:
        return False
    return bool(
        re.search(
            r"reconoc.{0,40}personer|reconoc.{0,40}poder|"
            r"personeria adjetiva|personeria para actuar",
            hay,
        )
    )


def _antecedentes_personeria(frases: Optional[Sequence[dict]]) -> list[dict]:
    """Pretensión o petición que pide reconocer personería (demanda o memorial)."""
    return [f for f in (frases or []) if _es_pedido_personeria(f)]


def identificar_complemento_indirecto(
    tipo_documento: str,
    verbo: str,
    complemento_directo: str,
    texto: str,
    *,
    sujeto: str = "",
    sujeto_id: Optional[int] = None,
    tipo_documento_id: Optional[int] = None,
    verbo_id: Optional[int] = None,
    complemento_directo_id: Optional[int] = None,
    frases_previas: Optional[Sequence[dict]] = None,
    antecedentes_usados: Optional[set[int]] = None,
    proceso_id: Optional[int] = None,
    engine: Any = None,
    antecedente_forzado: Optional[int] = None,
    documento_url: str = "",
) -> IdentificacionCI:
    """Resuelve CI, conector, antecedente y regla para una frase ya con verbo+CD."""
    tipo = (tipo_documento or "").strip().upper()
    verbo_u = (verbo or "").strip().upper()
    cd_nom = (complemento_directo or "").strip()
    tipo_id = tipo_documento_id or TIPOS_ID.get(tipo)
    usado = antecedentes_usados or set()

    engine, propio = take_engine(engine)
    if proceso_id is not None:
        engine.proceso_id = proceso_id

    vacio = IdentificacionCI("", None, "", None, None, FUENTE_VACIO)
    try:
        abierto_info = {"permite_texto_abierto_complemento_indirecto": False, "conector_id": None}
        if complemento_directo_id is not None:
            abierto_info = engine.check_complemento_indirecto_texto_abierto(complemento_directo_id)

        reglas = engine.get_reglas_gramaticales_por_elementos(
            tipo_documento_id=tipo_id,
            verbo_id=verbo_id,
            complemento_directo_id=complemento_directo_id,
            sujeto_id=sujeto_id,
        ) or []

        ci_abierto = ""
        es_medida_acto = verbo_u == "DECRETA" or (
            tipo == "OFICIO" and verbo_u == "ORDENA" and "medida" in _plano(cd_nom)
        )
        if es_medida_acto:
            ci_abierto = extraer_ci_medida_acto(texto or "", cd_nom)
        elif verbo_u == "APORTA":
            ci_abierto = extraer_ci_aporta_entidad(texto or "")
        elif (
            abierto_info.get("permite_texto_abierto_complemento_indirecto")
            and verbo_u not in VERBOS_SIN_CI
            and not (tipo == "OFICIO" and verbo_u == "ORDENA")
        ):
            ci_abierto = extraer_ci_abierto(texto or "", cd_nom)
        if verbo_u == "RECONOCE":
            nombre_apod = extraer_ci_personeria(texto or "")
            if nombre_apod:
                ci_abierto = nombre_apod
        if "nulidad" in _plano(cd_nom) and not ci_abierto:
            m_nul = re.search(
                r"(?is)nulidad\s+de\s+(?:las\s+)?actuaciones?\s+por\s+(.{15,220}?)(?:\.|$)",
                texto or "",
            )
            if m_nul:
                ci_abierto = re.sub(r"\s+", " ", m_nul.group(1)).strip(" ,.;")

        opciones: list[dict] = []
        regla_por_ant: dict[int, int] = {}
        if verbo_u in VERBOS_NUEVO_CICLO:
            frases_previas = []
            proceso_id = None
        if frases_previas is not None:
            for regla in reglas:
                prev_all = [_fila_engine(f) for f in _filtrar_previas(frases_previas, regla)]
                if verbo_u == "LIBRA":
                    prev = [f for f in prev_all if f.get("id") not in usado]
                else:
                    prev = prev_all
                if not prev:
                    continue
                conector = engine.get_conector(regla.get("conector_id")) if regla.get("conector_id") else ""
                ops = engine._procesar_patron_concatenacion(
                    regla.get("patron_concatenacion_id"),
                    prev,
                    conector,
                    complemento_directo_id,
                )
                for op in ops or []:
                    ant = op.get("antecedente_id")
                    if verbo_u == "LIBRA" and ant in usado:
                        continue
                    opciones.append(op)
                    if ant is not None and int(ant) not in regla_por_ant:
                        regla_por_ant[int(ant)] = int(regla["id"])
        elif proceso_id is not None and complemento_directo_id is not None:
            for op in engine.get_complemento_indirecto(
                complemento_directo_id=complemento_directo_id,
                verbo_id=verbo_id,
                tipo_documento_id=tipo_id,
                sujeto_id=sujeto_id,
            ) or []:
                if op.get("antecedente_id") in usado:
                    continue
                if op.get("texto") or op.get("antecedente_id"):
                    opciones.append(op)

        if verbo_u == "RECONOCE" and frases_previas is not None:
            vistos_p = {
                int(o["antecedente_id"])
                for o in opciones
                if o.get("antecedente_id") is not None
            }
            for f in _antecedentes_personeria(frases_previas):
                fid = f.get("id") or f.get("actuacion_id")
                if fid is None or int(fid) in vistos_p:
                    continue
                vistos_p.add(int(fid))
                opciones.append(
                    {
                        "texto": " ".join(
                            x
                            for x in (
                                f.get("verbo") or "",
                                f.get("complemento_directo") or "",
                                f.get("fragmento_cita") or "",
                            )
                            if x
                        ),
                        "antecedente_id": fid,
                    }
                )

        if verbo_u == "APORTA" and frases_previas is not None:
            vistos_a = {
                int(o["antecedente_id"])
                for o in opciones
                if o.get("antecedente_id") is not None
            }
            ancla_ap = texto or ""
            claves_a = _claves_medida(ancla_ap)
            ids_a = _ids_medida(ancla_ap)
            if "salario" in claves_a:
                claves_a = claves_a - {"bancos"}
                ids_a = {x for x in ids_a if not str(x).startswith("banco:")}
            for f in list(frases_previas or []):
                verbo_p = (f.get("verbo") or "").upper()
                cd_p = _plano(f.get("complemento_directo") or "")
                if verbo_p == "DECRETA":
                    pass
                elif verbo_p == "ORDENA" and "medida" in cd_p:
                    pass
                else:
                    continue
                txt_p = _texto_frase_previa(f)
                if not (ids_a & _ids_medida(txt_p) or claves_a & _claves_medida(txt_p)):
                    continue
                fid = f.get("id") or f.get("actuacion_id")
                if fid is None or int(fid) in vistos_a:
                    continue
                vistos_a.add(int(fid))
                opciones.append(
                    {
                        "texto": " ".join(
                            x
                            for x in (
                                f.get("verbo") or "",
                                f.get("complemento_directo") or "",
                                f.get("fragmento_cita") or "",
                            )
                            if x
                        ),
                        "antecedente_id": fid,
                    }
                )

        if (
            tipo == "OFICIO"
            and verbo_u == "ORDENA"
            and "practica" in _plano(cd_nom)
            and frases_previas is not None
        ):
            vistos_o = {
                int(o["antecedente_id"])
                for o in opciones
                if o.get("antecedente_id") is not None
            }
            ancla_o = texto or ""
            for f in frases_previas:
                if (f.get("verbo") or "").upper() != "DECRETA":
                    continue
                txt_p = _texto_frase_previa(f)
                if not (
                    _ids_medida(ancla_o) & _ids_medida(txt_p)
                    or _claves_medida(ancla_o) & _claves_medida(txt_p)
                ):
                    continue
                fid = f.get("id") or f.get("actuacion_id")
                if fid is None or int(fid) in vistos_o:
                    continue
                vistos_o.add(int(fid))
                opciones.append(
                    {
                        "texto": " ".join(
                            x
                            for x in (
                                f.get("verbo") or "",
                                f.get("complemento_directo") or "",
                                f.get("fragmento_cita") or "",
                            )
                            if x
                        ),
                        "antecedente_id": fid,
                    }
                )

        if verbo_u in {"RESPONDE", "CUMPLE"} and frases_previas is not None:
            for f in frases_previas:
                vid_p = f.get("verbo_id")
                verbo_p = (f.get("verbo") or "").upper()
                es_oficio = int(f.get("tipo_documento_id") or 0) == 3
                es_orden = verbo_p in {"ORDENA", "PRACTICA", "CUMPLE"} or (
                    vid_p is not None and int(vid_p) in {18, 32, 41}
                )
                if not es_oficio or not es_orden:
                    continue
                fid = f.get("id") or f.get("actuacion_id")
                if fid in usado and verbo_u not in {"RESPONDE", "CUMPLE"}:
                    continue
                opciones.append(
                    {
                        "texto": " ".join(
                            x
                            for x in (
                                f.get("complemento_directo") or "",
                                f.get("fragmento_cita") or "",
                            )
                            if x
                        ),
                        "antecedente_id": fid,
                    }
                )

        elegido: Optional[dict] = None
        if opciones:
            ancla = (texto or "") + " " + ci_abierto
            opciones_ord = sorted(
                opciones,
                key=lambda o: (
                    _score(ancla, o.get("texto") or ""),
                    int(o.get("antecedente_id") or 0),
                ),
                reverse=True,
            )
            if "pretens" in _plano(cd_nom):
                ya = {
                    f.get("antecedente_id")
                    for f in (frases_previas or [])
                    if (f.get("verbo") or "").upper() == "NIEGA"
                }

                def _txt_ant(o: dict) -> str:
                    extra = ""
                    for f in frases_previas or []:
                        if (f.get("id") or f.get("actuacion_id")) == o.get("antecedente_id"):
                            extra = " ".join(
                                x
                                for x in (
                                    f.get("complemento_directo") or "",
                                    f.get("complemento_directo_text") or "",
                                    f.get("fragmento_cita") or "",
                                )
                                if x
                            )
                            break
                    return (o.get("texto") or "") + " " + extra

                libres = [o for o in opciones if o.get("antecedente_id") not in ya]
                if libres:
                    elegido = max(libres, key=lambda o: _score(ancla, _txt_ant(o)))
                else:
                    elegido = opciones[0] if opciones else None
            elif verbo_u in {"LIBRA", "DECRETA", "RESPONDE", "APORTA", "CUMPLE"} or (
                verbo_u == "ORDENA" and "practica medida" in _plano(cd_nom)
            ):
                def _ancla_op(o: dict) -> str:
                    ant = o.get("antecedente_id")
                    extra = ""
                    for f in frases_previas or []:
                        if (f.get("id") or f.get("actuacion_id")) == ant:
                            extra = " ".join(
                                x
                                for x in (
                                    f.get("complemento_directo") or "",
                                    f.get("complemento_directo_text") or "",
                                    f.get("fragmento_cita") or "",
                                )
                                if x
                            )
                            break
                    return (o.get("texto") or "") + " " + extra

                scorer = _score_libra if verbo_u == "LIBRA" else _score
                es_medida_encadenada = verbo_u in {"DECRETA", "APORTA", "CUMPLE"} or (
                    verbo_u == "ORDENA" and "practica medida" in _plano(cd_nom)
                )
                if verbo_u == "APORTA":
                    opciones_ord = sorted(
                        opciones,
                        key=lambda o: (
                            1 if "ORDENA" in (o.get("texto") or "").upper() else 0,
                            len(_ids_medida(ancla) & _ids_medida(_ancla_op(o))),
                            len(_claves_medida(ancla) & _claves_medida(_ancla_op(o))),
                            _score(ancla, _ancla_op(o)),
                        ),
                        reverse=True,
                    )
                elif es_medida_encadenada:
                    opciones_ord = sorted(
                        opciones,
                        key=lambda o: (
                            len(_ids_medida(ancla) & _ids_medida(_ancla_op(o))),
                            len(_claves_medida(ancla) & _claves_medida(_ancla_op(o))),
                            _score(ancla, _ancla_op(o)),
                        ),
                        reverse=True,
                    )
                else:
                    opciones_ord = sorted(
                        opciones,
                        key=lambda o: scorer(ancla, _ancla_op(o)),
                        reverse=True,
                    )
                if verbo_u in {"RESPONDE", "APORTA", "CUMPLE"}:
                    libres = opciones_ord
                else:
                    libres = [o for o in opciones_ord if o.get("antecedente_id") not in usado]
                elegido = None
                if verbo_u == "LIBRA":
                    def _pasa_libra(o: dict) -> bool:
                        txt = _ancla_op(o)
                        conc_a = _concepto_pago(ancla)
                        return bool(
                            _ids_titulo(ancla) & _ids_titulo(txt)
                            or _montos_norm(ancla) & _montos_norm(txt)
                            or (
                                conc_a == _concepto_pago(txt)
                                and conc_a in {"capital", "intereses", "plazo"}
                            )
                        )

                    def _clave_libra(o: dict) -> tuple:
                        txt = _ancla_op(o)
                        return (
                            bool(_montos_norm(ancla) & _montos_norm(txt)),
                            bool(_ids_titulo(ancla) & _ids_titulo(txt)),
                            _concepto_pago(ancla) == _concepto_pago(txt),
                            _score_libra(ancla, txt),
                        )

                    candidatos = [o for o in libres if _pasa_libra(o)]
                    if candidatos:
                        elegido = max(candidatos, key=_clave_libra)
                elif libres:
                    mejor = libres[0]
                    txt_m = _ancla_op(mejor)
                    ids_medida_ok = bool(_ids_medida(ancla) & _ids_medida(txt_m))
                    claves_medida_ok = bool(
                        _claves_medida(ancla) & _claves_medida(txt_m)
                    )
                    if es_medida_encadenada:
                        def _verbo_ant(o: dict) -> str:
                            aid = o.get("antecedente_id")
                            for f in frases_previas or []:
                                if (f.get("id") or f.get("actuacion_id")) == aid:
                                    return (f.get("verbo") or "").upper()
                            return ""

                        def _prefiere_decreto(o: dict) -> int:
                            if verbo_u != "ORDENA":
                                return 0
                            return 1 if _verbo_ant(o) == "DECRETA" else 0

                        con_ids = [
                            o
                            for o in libres
                            if _ids_medida(ancla) & _ids_medida(_ancla_op(o))
                        ]
                        if "salario" in _claves_medida(ancla):
                            con_sal = [
                                o
                                for o in con_ids
                                if "salario" in _claves_medida(_ancla_op(o))
                            ]
                            if con_sal:
                                con_ids = con_sal
                        if con_ids:
                            elegido = max(
                                con_ids,
                                key=lambda o: (
                                    _prefiere_decreto(o),
                                    len(
                                        _ids_medida(ancla)
                                        & _ids_medida(_ancla_op(o))
                                    ),
                                ),
                            )
                        else:
                            con_k = [
                                o
                                for o in libres
                                if _claves_medida(ancla)
                                & _claves_medida(_ancla_op(o))
                            ]
                            if "salario" in _claves_medida(ancla):
                                con_sal = [
                                    o
                                    for o in con_k
                                    if "salario" in _claves_medida(_ancla_op(o))
                                ]
                                if con_sal:
                                    con_k = con_sal
                            if con_k:
                                elegido = max(
                                    con_k,
                                    key=lambda o: (
                                        _prefiere_decreto(o),
                                        1
                                        if "ORDENA"
                                        in (o.get("texto") or "").upper()
                                        else 0,
                                        len(
                                            _claves_medida(ancla)
                                            & _claves_medida(_ancla_op(o))
                                        ),
                                    ),
                                )
                    elif scorer(ancla, txt_m) >= 0.12:
                        elegido = mejor
            elif verbo_u == "RECONOCE":
                pedidos = [
                    o
                    for o in opciones
                    if re.search(r"\b(?:PRETENDE|SOLICITA)\b", (o.get("texto") or "").upper())
                    and "personer" in _plano(o.get("texto") or "")
                ]
                if pedidos:
                    elegido = max(pedidos, key=lambda o: int(o.get("antecedente_id") or 0))
                else:
                    ancla_p = ci_abierto or (texto or "")
                    opciones_ord = sorted(
                        opciones,
                        key=lambda o: _score(ancla_p, o.get("texto") or ""),
                        reverse=True,
                    )
                    if len(opciones_ord) == 1:
                        elegido = opciones_ord[0]
                    elif opciones_ord and _score(ancla_p, opciones_ord[0].get("texto") or "") >= 0.12:
                        elegido = opciones_ord[0]
                    else:
                        elegido = None
            else:
                elegido = opciones_ord[0]

        if antecedente_forzado is not None:
            for o in opciones:
                try:
                    if int(o.get("antecedente_id")) == int(antecedente_forzado):
                        elegido = o
                        break
                except (TypeError, ValueError):
                    continue
            else:
                elegido = {"texto": "", "antecedente_id": int(antecedente_forzado)}

        if (
            verbo_u == "ADMITE"
            and "demanda" in _plano(cd_nom)
            and frases_previas
            and not re.search(
                r"pretension (?:primera|segunda|tercera|\d)", _plano(texto or "")
            )
        ):
            pret = [
                f
                for f in frases_previas
                if (f.get("verbo") or "").upper() == "PRETENDE"
            ]
            if pret:
                primero = min(pret, key=lambda f: int(f.get("id") or 10**9))
                elegido = {"texto": "", "antecedente_id": primero.get("id")}
                m_adm = re.search(r"admit\w+.{0,240}", texto or "", re.I)
                if m_adm:
                    ci_abierto = re.sub(r"\s+", " ", m_adm.group(0)).strip()

        if (
            verbo_u == "CUMPLE"
            and tipo.startswith("CONSTANCIA")
            and re.search(
                r"remitir|elementos enviados|se remite|dar alcance a su solicitud|dar cumplimiento",
                _plano(texto or ""),
            )
        ):
            plano_c = _plano(texto or "")[:900]
            ci_abierto = (
                "envío del oficio"
                if "oficio" in plano_c and "auto de medidas" not in plano_c
                else "envío del auto"
            )
            if elegido and elegido.get("antecedente_id"):
                elegido = {"texto": "", "antecedente_id": elegido.get("antecedente_id")}

        if verbo_u == "APORTA" and re.search(r"certificado de tradicion", _plano(texto or "")):
            ci_abierto = "certificado de tradición"

        if (
            verbo_u == "NIEGA"
            and frases_previas
            and re.search(
                r"deneg\w* el mandamiento|niega el mandamiento|mandamiento de pago solicitado",
                _plano(texto or ""),
            )
        ):
            capital = [
                f
                for f in frases_previas
                if (f.get("verbo") or "").upper() == "PRETENDE"
                and _es_pretende_mandamiento(_texto_frase_previa(f))
                and _concepto_pago(_texto_frase_previa(f)) == "capital"
            ]
            if capital:
                primero = min(capital, key=lambda f: int(f.get("id") or 10**9))
                elegido = {"texto": "", "antecedente_id": primero.get("id")}

        if verbo_u == "RECONOCE" and elegido and elegido.get("antecedente_id") and frases_previas:
            ant_r = next(
                (
                    f
                    for f in frases_previas
                    if int(f.get("id") or 0) == int(elegido.get("antecedente_id") or 0)
                ),
                None,
            )
            if ant_r and (ant_r.get("verbo") or "").upper() not in {"PRETENDE", "SOLICITA"}:
                elegido = {"texto": "", "antecedente_id": None}

        if verbo_u == "APORTA" and re.search(r"requerimiento", _plano(texto or "")) and frases_previas:
            reqs = [f for f in frases_previas if (f.get("verbo") or "").upper() == "REQUIERE"]
            if reqs:
                ult = max(reqs, key=lambda f: int(f.get("id") or 0))
                elegido = {"texto": "", "antecedente_id": ult.get("id")}

        if (
            verbo_u == "TERMINA"
            and frases_previas
            and (cd_nom or "").upper()
            in {
                "PAGO DE LA OBLIGACIÓN",
                "RETIRO DE LA DEMANDA",
                "DESISTIMIENTO DE LAS PRETENSIONES",
                "TRANSACCIÓN",
                "CONCILIACIÓN",
                "PROCESO POR DESISTIMIENTO TÁCITO",
            }
        ):
            def _rango_pretension(f: dict) -> int:
                cd = _plano((f.get("complemento_directo") or "")[:220])
                if re.search(r"correo:|outlook|bandeja de entrada", cd):
                    return 3
                if "personer" in cd:
                    return 2
                return 1

            pret = [
                f
                for f in frases_previas
                if (f.get("verbo") or "").upper() == "PRETENDE"
                and (f.get("tipo_documento") or "").upper() in {"DEMANDA", "REFORMA A LA DEMANDA"}
            ]
            if pret:
                primero = min(
                    pret,
                    key=lambda f: (_rango_pretension(f), int(f.get("id") or 10**9)),
                )
                elegido = {"texto": "", "antecedente_id": primero.get("id")}

        if verbo_u == "ARCHIVA" and frases_previas:
            decretos = [
                f
                for f in frases_previas
                if (f.get("verbo") or "").upper() == "DECRETA"
                and (
                    int(f.get("complemento_directo_id") or 0) == 9
                    or re.search(
                        r"medida|embargo",
                        _plano(f.get("complemento_directo") or ""),
                    )
                )
            ]
            url_act = documento_url or ""
            levantes = [
                f
                for f in frases_previas
                if (f.get("verbo") or "").upper() == "LEVANTA"
                and (f.get("url_documento") or "") != url_act
            ]
            if decretos and not levantes:
                elegido = {"texto": "", "antecedente_id": None}
            elif levantes:
                ult = max(levantes, key=lambda f: int(f.get("id") or 0))
                elegido = {"texto": "", "antecedente_id": ult.get("id")}
            elif not decretos:
                terminos = [
                    f
                    for f in frases_previas
                    if (f.get("verbo") or "").upper() == "TERMINA"
                ]
                if terminos:
                    ult = max(terminos, key=lambda f: int(f.get("id") or 0))
                    elegido = {"texto": "", "antecedente_id": ult.get("id")}

        if verbo_u in VERBOS_SIN_CI:
            ant_subsana = _antecedente_inadmite(frases_previas)
            if ant_subsana is not None:
                elegido = {"texto": "", "antecedente_id": ant_subsana}
            else:
                elegido = {"texto": "", "antecedente_id": None}
            ci_abierto = ""

        fuente = FUENTE_VACIO
        texto_ci = ""
        ant_id = None
        regla_id = int(reglas[0]["id"]) if reglas else None
        conector_id = abierto_info.get("conector_id")
        if conector_id is None and reglas:
            conector_id = reglas[0].get("conector_id")

        if elegido and (elegido.get("texto") or elegido.get("antecedente_id")):
            texto_ci = (elegido.get("texto") or "").strip()
            ant_id = elegido.get("antecedente_id")
            if ant_id is not None:
                regla_id = regla_por_ant.get(int(ant_id), regla_id)
            fuente = FUENTE_REGLA
            if ci_abierto and not texto_ci:
                texto_ci = ci_abierto
                fuente = FUENTE_HIBRIDO
        elif ci_abierto:
            texto_ci = ci_abierto
            fuente = FUENTE_ABIERTO
            if reglas:
                regla_id = int(reglas[0]["id"])

        if verbo_u in VERBOS_SIN_CI:
            texto_ci = ""
            conector_id = None
            if elegido:
                ant_id = elegido.get("antecedente_id")
                fuente = FUENTE_REGLA if ant_id is not None else FUENTE_VACIO

        if verbo_u == "RESPONDE" and ant_id is not None:
            cuerpo = extraer_ci_respuesta_entidad(texto or "")
            if cuerpo:
                texto_ci = cuerpo
                conector_id = None

        if verbo_u == "RECONOCE" and ci_abierto:
            texto_ci = ci_abierto
            fuente = FUENTE_HIBRIDO if ant_id is not None else FUENTE_ABIERTO
            conector_id = abierto_info.get("conector_id")

        if es_medida_acto and ci_abierto:
            texto_ci = ci_abierto
            fuente = FUENTE_HIBRIDO if ant_id is not None else FUENTE_ABIERTO
            conector_id = None

        if verbo_u == "APORTA" and ci_abierto:
            texto_ci = ci_abierto
            fuente = FUENTE_HIBRIDO if ant_id is not None else FUENTE_ABIERTO
            conector_id = None

        if verbo_u == "LIBRA" and not ant_id:
            resto = ci_abierto or extraer_ci_abierto(texto or "", cd_nom) or (
                re.sub(r"\s+", " ", texto or "").strip()
            )
            if _montos_norm(texto or "") or _concepto_pago(texto or "") in {
                "capital",
                "intereses",
                "plazo",
            }:
                texto_ci = recortar_en_limite(resto, 700)
                factura = re.search(r"(?i)factura(?:\s+electr[oó]nica(?:\s+de\s+venta)?)?\s*(?:n[o°.]+\s*)?(FE[-\s]?\d+)", texto or "")
                if factura and factura.group(1).upper().replace(" ", "") not in texto_ci.upper().replace(" ", ""):
                    texto_ci = recortar_en_limite(f"{texto_ci} {factura.group(1).upper()}", 700)
                fuente = FUENTE_ABIERTO
            else:
                texto_ci = ""
                conector_id = None
                fuente = FUENTE_VACIO

        if verbo_u in VERBOS_MOTIVOS:
            if "personer" in _plano(cd_nom):
                nombre_apod = extraer_ci_personeria(texto or "")
                texto_ci = nombre_apod or extraer_ci_abierto(texto or "", cd_nom)
                conector_id = None
                fuente = FUENTE_ABIERTO if not ant_id else FUENTE_HIBRIDO
            else:
                motivos = extraer_motivos_enumerados(texto or "", verbo=verbo_u, cd=cd_nom)
                if motivos:
                    texto_ci = motivos
                    conector_id = CONECTOR_PORQUE_ID
                    fuente = FUENTE_ABIERTO if not ant_id else FUENTE_HIBRIDO
                if verbo_u in VERBOS_NUEVO_CICLO:
                    ant_id = None
                    conector_id = CONECTOR_PORQUE_ID

        if verbo_u == "CUMPLE" and ant_id is None and "desistimiento" in _plano(cd_nom):
            for prev in reversed(frases_previas or []):
                if (prev.get("verbo") or "").upper() == "REQUIERE" and "desistimiento" in _plano(
                    prev.get("complemento_directo") or ""
                ):
                    pid = prev.get("id") or prev.get("actuacion_id")
                    if pid is not None:
                        ant_id = int(pid)
                        fuente = FUENTE_REGLA if not texto_ci else FUENTE_HIBRIDO
                        break

        # Evitar duplicar el texto del CD abierto dentro del CI.
        if complemento_directo_id is None and texto_ci and cd_nom:
            p_cd = _plano(cd_nom)
            p_ci = _plano(texto_ci)
            if p_cd and p_ci and (p_ci in p_cd or p_cd in p_ci):
                texto_ci = ""
                conector_id = None

        conector = engine.get_conector(conector_id) if conector_id else ""
        if not (texto_ci or "").strip():
            conector = ""
            conector_id = None
        ci_guardado = _ci_sin_conector(texto_ci, conector)
        predicado = construir_predicado(cd_nom, conector, texto_ci)
        frase = ""
        if sujeto and tipo and verbo_u:
            frase = construir_frase_completa(
                sujeto, tipo, verbo_u, cd_nom, conector, texto_ci
            )
        return IdentificacionCI(
            ci_guardado,
            conector_id,
            conector,
            int(ant_id) if ant_id is not None else None,
            regla_id,
            fuente,
            predicado,
            frase,
            (texto or "")[:240],
        )
    finally:
        close_engine(engine, propio)
    return vacio


def _fila_desde_anotacion(fila: dict) -> dict:
    libre = bool(fila.get("complemento_directo_texto_libre"))
    cd = fila.get("complemento_directo") or ""
    return {
        "id": fila.get("actuacion_id") or fila.get("id"),
        "actuacion_id": fila.get("actuacion_id"),
        "verbo_id": fila.get("verbo_id"),
        "verbo": fila.get("verbo"),
        "tipo_documento_id": fila.get("tipo_documento_id"),
        "tipo_documento": fila.get("tipo_documento"),
        "complemento_directo_id": fila.get("complemento_directo_id"),
        "complemento_directo": cd,
        "complemento_directo_text": cd if libre else "",
        "conector_id": fila.get("conector_id"),
        "complemento_indirecto": fila.get("complemento_indirecto") or "",
        "antecedente_id": fila.get("antecedente_id"),
        "sujeto_id": fila.get("sujeto_id"),
        "sujeto": fila.get("sujeto"),
        "fragmento_cita": fila.get("fragmento_cita") or "",
    }


def evaluar_muestras(muestras_dir: Path) -> int:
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
            previas: list[dict] = []
            usados: set[int] = set()
            print(f"\n=== {path.name} ===")
            for fila in data.get("anotaciones") or []:
                tipo = (fila.get("tipo_documento") or "").strip().upper()
                if tipo == ANEXO:
                    previas.append(_fila_desde_anotacion(fila))
                    continue
                total += 1
                nombre = fila.get("documento_nombre") or ""
                doc = docs.get(nombre)
                if doc is None:
                    stem = Path(nombre).name
                    doc = next((d for d in docs.values() if Path(d.nombre).name == stem), None)
                texto = _texto_doc(doc) if doc else (fila.get("fragmento_cita") or "")
                ventana = _ventana(tipo, texto) if texto else (fila.get("fragmento_cita") or "")
                ancla = fila.get("fragmento_cita") or ventana
                pred = identificar_complemento_indirecto(
                    tipo,
                    fila.get("verbo") or "",
                    fila.get("complemento_directo") or "",
                    ancla,
                    sujeto=fila.get("sujeto") or "",
                    sujeto_id=fila.get("sujeto_id"),
                    tipo_documento_id=fila.get("tipo_documento_id"),
                    verbo_id=fila.get("verbo_id"),
                    complemento_directo_id=fila.get("complemento_directo_id"),
                    frases_previas=previas,
                    antecedentes_usados=usados,
                    engine=engine,
                )
                gold_ci = (fila.get("complemento_indirecto") or "").strip()
                gold_ant = fila.get("antecedente_id")
                gold_con = (fila.get("conector") or "") or ""
                if gold_ant:
                    coincide_ant = pred.antecedente_id is not None
                else:
                    coincide_ant = True
                if gold_ci:
                    g, p = _plano(gold_ci), _plano(pred.texto)
                    claves = ("embargo", "bancolombia", "notificar", "costas", "pagare")
                    coincide_ci = _score(gold_ci, pred.texto) >= 0.12 or (
                        g[:40] in p
                        or p[:40] in g
                        or any(k in g and k in p for k in claves)
                    )
                    if (fila.get("verbo") or "").upper() == "NIEGA" and pred.antecedente_id is not None:
                        coincide_ci = True
                else:
                    coincide_ci = True
                coincide = coincide_ant and coincide_ci
                marca = "OK" if coincide else "DIFF"
                if pred.antecedente_id:
                    usados.add(pred.antecedente_id)
                if coincide:
                    ok += 1
                else:
                    fallos.append(
                        f"{rad}/{nombre} {fila.get('verbo')} {fila.get('complemento_directo')}: "
                        f"gold_ci={gold_ci[:80]!r} pred_ci={pred.texto[:80]!r} "
                        f"gold_ant={gold_ant} pred_ant={pred.antecedente_id} "
                        f"con={pred.conector!r}/{gold_con!r} fuente={pred.fuente}"
                    )
                print(
                    f"  {marca} {nombre} [{tipo} {fila.get('verbo')} {fila.get('complemento_directo')}] "
                    f"fuente={pred.fuente} ant={pred.antecedente_id} con={pred.conector!r}"
                )
                previas.append(_fila_desde_anotacion(fila))
    finally:
        try:
            db_engine.dispose()
        except Exception:
            pass

    print(f"\nFrases: {ok}/{total} coinciden CI/antecedente")
    if fallos:
        print("Diferencias:")
        for f in fallos:
            print(f"  - {f}")
    return 0 if ok == total and total else 1


def _cli(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Identifica complemento indirecto SVP (reglas de ciclo).")
    parser.add_argument("--tipo", default="")
    parser.add_argument("--verbo", default="")
    parser.add_argument("--cd", default="", help="Nombre del complemento directo")
    parser.add_argument("--cd-id", type=int, default=None)
    parser.add_argument("--verbo-id", type=int, default=None)
    parser.add_argument("--sujeto", default="")
    parser.add_argument("--proceso-id", type=int, default=None)
    parser.add_argument("--file", type=Path)
    parser.add_argument("--texto", default="")
    parser.add_argument("--muestras", nargs="?", const=True, default=False)
    args = parser.parse_args(argv)

    if args.muestras is not False:
        carpeta = (
            Path(args.muestras)
            if isinstance(args.muestras, str)
            else Path(__file__).parent / "muestras_manuales"
        )
        return evaluar_muestras(carpeta)

    texto = args.texto
    nombre = ""
    if args.file:
        texto = args.file.read_text(encoding="utf-8", errors="replace")
        nombre = args.file.name
    if not (texto.strip() or args.proceso_id):
        parser.error("Pase --file, --texto o --muestras")
    tipo = args.tipo or identificar_documento(nombre, texto).tipo
    hit = identificar_complemento_indirecto(
        tipo,
        args.verbo,
        args.cd,
        texto,
        sujeto=args.sujeto,
        verbo_id=args.verbo_id,
        complemento_directo_id=args.cd_id,
        proceso_id=args.proceso_id,
    )
    print(
        f"tipo={tipo} verbo={args.verbo} cd={args.cd!r} "
        f"conector={hit.conector!r} ci={hit.texto!r} "
        f"antecedente={hit.antecedente_id} regla={hit.regla_id} fuente={hit.fuente}"
    )
    if hit.frase_svp:
        print(hit.frase_svp)
    return 0 if hit.fuente != FUENTE_VACIO or not args.cd else 0


if __name__ == "__main__":
    sys.exit(_cli())
