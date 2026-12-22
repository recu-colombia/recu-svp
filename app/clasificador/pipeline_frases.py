"""Genera frases SVP (tipo → verbos → CD → CI → regla) con previas en memoria."""

from __future__ import annotations

import difflib
import hashlib
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional

from app.application.services.expediente_md_parser import DocumentoExpediente
from app.application.services.rule_resolver import RuleResolver
from app.clasificador.identificar_complemento_directo import identificar_complementos_directos
from app.clasificador.identificar_complemento_indirecto import (
    asignar_pronunciamiento_mandamiento,
    identificar_complemento_indirecto,
)
from app.clasificador.revision_frases import revisar_actuaciones_con_ia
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
    TIPOS_SVP,
    es_remision_al_juzgado,
    identificar_documento,
)
from app.clasificador.identificar_fecha_actuacion import (
    extraer_fecha_correo,
    extraer_fecha_reparto,
    identificar_fecha_actuacion,
)
from app.clasificador.identificar_sujeto import identificar_sujeto
from app.clasificador.identificar_verbos import _es_solicitud_medida, identificar_verbos
from app.domain.models import SubjectDocumentPair
from app.interfaces.http.v2.schemas import ActuacionGeneradaDTO

logger = logging.getLogger(__name__)


@dataclass
class EstadoFrases:
    previas: list[dict[str, Any]] = field(default_factory=list)
    usados: set[int] = field(default_factory=set)
    siguiente_id: int = 1


def _bloque_medidas_cautelares(texto: str, max_chars: int = 3500) -> str:
    raw = texto or ""
    m_mc = re.search(
        r"(?:^|\n)\s*(?:[IVX]+\.?\s*)?(?:CAP[IÍ]TULO\s+[IVX]+\.?\s*)?MEDIDAS\s+CAUTELARES\b",
        raw,
        re.I,
    ) or re.search(r"(?:^|\n)\s*SOLICITUD\s+DE\s+MEDIDAS?\b", raw, re.I)
    if not m_mc:
        return ""
    ini = m_mc.start()
    resto = raw[ini:]
    m_fin = re.search(
        r"(?im)\n\s*(?:[IVX]+\.?\s*)?(?:PRUEBAS|ANEXOS|FUNDAMENTOS|COMPETENCIA|"
        r"NOTIFICACIONES|JURAMENTO|CUANT[IÍ]A|PROCESO\s*,?\s*COMPETENCIA)\b",
        resto[40:],
    )
    if m_fin:
        return resto[: 40 + m_fin.start()][:max_chars].strip()
    return resto[:max_chars].strip()


def tipos_del_documento(tipo_principal: str, texto: str) -> list[str]:
    tipos: list[str] = []
    principal = (tipo_principal or "").strip().upper()
    if principal in TIPOS_SVP:
        tipos.append(principal)
    raw = texto or ""
    if principal == CONSTANCIA and re.search(
        r"me permito remitir|elementos enviados|se complet[oó] la entrega|"
        r"constancia de env[ií]o|remitir oficio|se remite auto|remite auto de medidas|"
        r"dar alcance a su solicitud",
        raw[:1200],
        re.I,
    ):
        return tipos
    upper = raw.upper()
    if principal in {DEMANDA, REFORMA}:
        m_mc = re.search(
            r"(?:^|\n)\s*(?:[IVX]+\.?\s*)?(?:CAP[IÍ]TULO\s+[IVX]+\.?\s*)?MEDIDAS\s+CAUTELARES\b",
            raw,
            re.I,
        ) or re.search(r"(?:^|\n)\s*SOLICITUD\s+DE\s+MEDIDAS?\b", raw, re.I)
        if m_mc:
            bloque_mc = raw[m_mc.start() : m_mc.start() + 1200]
            if re.search(r"embarg|secuestr|decret(?:e|ar)\s+(?:las?\s+)?medida|cautelar", bloque_mc, re.I):
                if MEMORIAL not in tipos:
                    tipos.append(MEMORIAL)
        if re.search(r"\bRESUELVE\b.{0,600}\bDECRET", raw, re.I | re.S):
            if AUTO not in tipos:
                tipos.append(AUTO)
        return tipos
    if principal in {SENTENCIA, MEMORIAL, OFICIO}:
        return tipos
    if (
        "RESUELVE" in upper
        or "DECISIÓN" in upper
        or "DECISION" in upper
        or "DECRETA:" in upper
        or ("DECRETA" in upper and "MEDIDA" in upper)
    ):
        if AUTO not in tipos and principal != SENTENCIA:
            tipos.append(AUTO)
    cabeza = raw[:1200]
    if re.search(
        r"constancia secretarial|informe secretarial|hace constar",
        cabeza,
        re.I,
    ):
        if CONSTANCIA not in tipos:
            tipos.insert(0, CONSTANCIA)
    if principal != AUTO and any(
        m in upper for m in ("MEDIDAS CAUTELARES", "SOLICITUD DE MEDIDA", "DECRETO DE MEDIDA")
    ):
        if MEMORIAL not in tipos and principal != MEMORIAL:
            tipos.append(MEMORIAL)
    vistos: set[str] = set()
    out: list[str] = []
    for t in tipos:
        if t not in vistos:
            vistos.add(t)
            out.append(t)
    return out


def _reparto_de_documentos(
    documentos: list[DocumentoExpediente],
) -> tuple[Optional[date], str]:
    """Misma heurística que Clasificador_SVP._reparto_de_filas."""
    for doc in documentos:
        n = Path(doc.nombre or "").name.lower()
        if "acta" not in n and "reparto" not in n:
            continue
        hit = extraer_fecha_reparto(doc.texto or "")
        if hit:
            return hit[0], hit[1]
    mejor: Optional[tuple[date, str]] = None
    for doc in documentos:
        texto = doc.texto or ""
        if not es_remision_al_juzgado(texto):
            continue
        p = re.sub(r"\s+", " ", texto[:2000]).lower()
        if not re.search(r"demanda ejecutiva|radicar demanda|me permito radicar", p):
            continue
        if re.search(r"subsan", p):
            continue
        correo = extraer_fecha_correo(texto)
        if not correo:
            continue
        fecha, frag, _metodo = correo
        if mejor is None or fecha < mejor[0]:
            mejor = (fecha, frag)
    if mejor:
        return mejor
    return None, ""


def _sujeto_para_tipo(
    tipo: str,
    pairs: list[SubjectDocumentPair],
    *,
    id_sujeto_preferido: int | None = None,
) -> SubjectDocumentPair | None:
    tipo_id = TIPOS_ID.get((tipo or "").strip().upper())
    if tipo_id is None:
        return None
    mismos = [p for p in pairs if p.id_tipo_documento == tipo_id]
    if not mismos:
        return None
    if id_sujeto_preferido is not None:
        for p in mismos:
            if p.id_sujeto == id_sujeto_preferido:
                return p
    return mismos[0]


def _prefijo_archivo(nombre: str) -> Optional[int]:
    digitos: list[str] = []
    for ch in Path(nombre).name:
        if ch.isdigit():
            digitos.append(ch)
        elif digitos:
            break
        else:
            return None
    return int("".join(digitos)) if digitos else None


def _huella_texto(texto: str) -> str:
    plano = re.sub(r"\s+", " ", (texto or "").lower()).strip()
    if len(plano) < 200:
        return ""
    return hashlib.sha1(plano[:2500].encode("utf-8", errors="ignore")).hexdigest()


def ordenar_documentos_svp(
    documentos: list[DocumentoExpediente],
    *,
    fecha_reparto: Optional[date] = None,
    fragmento_reparto: str = "",
) -> list[tuple[DocumentoExpediente, str]]:
    """Misma lógica que Clasificador_SVP.ordenar_documentos_svp (sin carpeta local)."""
    vistos: set[str] = set()
    huellas: set[str] = set()
    planos: list[tuple[str, str]] = []
    filas: list[tuple[DocumentoExpediente, str]] = []
    for doc in documentos:
        base = Path(doc.nombre).name
        if base in vistos:
            continue
        texto_visto = doc.texto or ""
        huella = _huella_texto(texto_visto)
        plano_doc = re.sub(r"[^a-z0-9]+", " ", (texto_visto or "").lower())[:1800]
        if huella and huella in huellas:
            continue
        stem = re.sub(r"^\d+", "", re.sub(r"[^a-z0-9]+", "", Path(doc.nombre).stem.lower()))
        if plano_doc and any(
            difflib.SequenceMatcher(None, plano_doc, prev).ratio() >= 0.99
            and difflib.SequenceMatcher(None, stem, prev_stem).ratio() >= 0.72
            for prev, prev_stem in planos
        ):
            continue
        vistos.add(base)
        if huella:
            huellas.add(huella)
        if plano_doc:
            planos.append((plano_doc, stem))
        filas.append((doc, texto_visto))

    fecha_rep = fecha_reparto
    frag_rep = fragmento_reparto
    if fecha_rep is None:
        fecha_rep, frag_rep = _reparto_de_documentos([d for d, _ in filas] or documentos)

    def _clave(row: tuple[DocumentoExpediente, str]) -> tuple:
        doc, texto = row
        tipo = identificar_documento(
            doc.nombre, texto or "", ruta=doc.ruta_relativa or doc.nombre
        ).tipo
        demanda = tipo in {DEMANDA, REFORMA}
        solicitud_medida = tipo != AUTO and _es_solicitud_medida(doc.nombre, texto or "")
        grupo = 0 if demanda else (1 if solicitud_medida else 2)
        fec = identificar_fecha_actuacion(
            tipo,
            texto or "",
            nombre_pdf=doc.nombre,
            fecha_reparto=fecha_rep,
            fragmento_reparto=frag_rep,
        ).fecha
        if (
            tipo == MEMORIAL
            and fecha_rep
            and re.search(r"\(reparto\)", (texto or "")[:1500], re.I)
            and (fec is None or fec < fecha_rep)
        ):
            fec = fecha_rep
        fecha_ord = 0 if grupo < 2 else (fec.toordinal() if fec else 10**9)
        pref = _prefijo_archivo(doc.nombre)
        rel = (doc.ruta_relativa or "").replace("\\", "/").lower()
        cuaderno_medidas = 1 if "medida" in rel else 0
        return (
            grupo,
            fecha_ord,
            cuaderno_medidas,
            0 if pref is not None else 1,
            pref if pref is not None else 10**9,
            Path(doc.nombre).name.lower(),
        )

    filas.sort(key=_clave)
    out: list[tuple[DocumentoExpediente, str]] = []
    huellas_final: set[str] = set()
    for doc, texto in filas:
        h = _huella_texto(texto)
        if h and h in huellas_final:
            continue
        if h:
            huellas_final.add(h)
        out.append((doc, texto))
    return out


def _as_previa(
    *,
    id_local: int,
    pair: SubjectDocumentPair,
    tipo: str,
    tipo_id: int | None,
    verbo: Any,
    cd: Any,
    ci: Any,
) -> dict[str, Any]:
    return {
        "id": id_local,
        "actuacion_id": id_local,
        "verbo_id": verbo.verbo_id,
        "verbo": verbo.verbo,
        "tipo_documento_id": tipo_id,
        "tipo_documento": tipo,
        "complemento_directo_id": cd.complemento_id,
        "complemento_directo": cd.complemento or "",
        "complemento_directo_text": (cd.complemento or "") if cd.texto_libre else "",
        "conector_id": ci.conector_id,
        "complemento_indirecto": ci.texto or "",
        "complemento_indirecto_text": ci.texto or "",
        "antecedente_id": ci.antecedente_id,
        "sujeto_id": pair.id_sujeto,
        "sujeto": pair.sujeto_nombre,
        "fragmento_cita": (cd.fragmento or verbo.fragmento or "")[:1000],
        "frase_completa": ci.frase_svp or "",
    }


def generar_frases_documentos(
    documentos: list[DocumentoExpediente],
    *,
    engine: Any,
    pairs: list[SubjectDocumentPair],
    rule_resolver: RuleResolver,
    proceso_id: int,
    usar_llm: bool = False,
    authorization: str | None = None,
    frases_previas: list[dict[str, Any]] | None = None,
    antecedentes_usados: list[int] | None = None,
) -> tuple[list[ActuacionGeneradaDTO], list[dict[str, str | int | float | None]]]:
    _ = rule_resolver  # las reglas las resuelve identificar_complemento_indirecto vía engine
    actuaciones: list[ActuacionGeneradaDTO] = []
    sin_clasificar: list[dict[str, str | int | float | None]] = []
    estado = EstadoFrases()
    ids_previos: list[int] = []
    for previa in frases_previas or []:
        fid = previa.get("id") or previa.get("actuacion_id")
        if fid is None:
            continue
        estado.previas.append(dict(previa))
        ids_previos.append(int(fid))
    for usado in antecedentes_usados or []:
        estado.usados.add(int(usado))
    if ids_previos:
        estado.siguiente_id = max(ids_previos) + 1
    textos_por_documento: dict[str, str] = {}
    frases_vistas: set[str] = set()
    libras_vistas: set[str] = set()
    fecha_reparto, fragmento_reparto = _reparto_de_documentos(documentos)
    ordenados = ordenar_documentos_svp(
        documentos,
        fecha_reparto=fecha_reparto,
        fragmento_reparto=fragmento_reparto,
    )

    for doc, texto in ordenados:
        texto = texto or doc.texto or ""
        textos_por_documento[doc.nombre] = texto
        ide = identificar_documento(doc.nombre, texto, ruta=doc.ruta_relativa)
        principal = (ide.tipo or "").strip().upper()
        if principal == ANEXO or principal not in TIPOS_SVP:
            sin_clasificar.append(
                {
                    "motivo": "tipo_documento_no_svp",
                    "documento": doc.nombre,
                    "tipo": principal or ide.tipo,
                }
            )
            continue

        for tipo in tipos_del_documento(principal, texto):
            tipo_id = TIPOS_ID.get(tipo)
            texto_tipo = texto
            if principal in {DEMANDA, REFORMA} and tipo == MEMORIAL:
                texto_tipo = _bloque_medidas_cautelares(texto)
                if not texto_tipo:
                    continue
            sujeto_hit = identificar_sujeto(
                tipo,
                texto,
                nombre_pdf=doc.nombre,
                proceso_id=proceso_id,
                engine=engine,
                usar_llm=usar_llm,
                crear_si_falta=False,
                authorization=authorization,
            )
            rues_meta = (sujeto_hit.detalle or {}).get("interviniente_rues")
            pair = _sujeto_para_tipo(
                tipo,
                pairs,
                id_sujeto_preferido=sujeto_hit.tipo_sujeto_id or None,
            )
            if pair is None:
                sin_clasificar.append(
                    {
                        "motivo": "sin_par_sujeto_documento",
                        "documento": doc.nombre,
                        "tipo": tipo,
                    }
                )
                continue

            fecha_hit = identificar_fecha_actuacion(
                tipo,
                texto,
                nombre_pdf=doc.nombre,
                fecha_reparto=fecha_reparto,
                fragmento_reparto=fragmento_reparto,
            )
            if (
                tipo == MEMORIAL
                and fecha_reparto
                and re.search(r"\(reparto\)", texto[:1500], re.I)
                and (fecha_hit.fecha is None or fecha_hit.fecha < fecha_reparto)
            ):
                fecha_hit.fecha = fecha_reparto
                fecha_hit.fuente = fragmento_reparto or "reparto"
                fecha_hit.metodo = "reparto"
            nombre_interviniente = (
                sujeto_hit.interviniente_nombre
                or sujeto_hit.nombre_detectado
                or None
            )
            if nombre_interviniente:
                nombre_interviniente = str(nombre_interviniente).strip() or None

            verbos = identificar_verbos(
                tipo,
                texto_tipo,
                nombre_pdf=doc.nombre,
                usar_llm=usar_llm,
                engine=engine,
            )
            if not verbos:
                sin_clasificar.append(
                    {
                        "motivo": "sin_verbos",
                        "documento": doc.nombre,
                        "tipo": tipo,
                    }
                )
                continue

            pares_mandamiento: dict[tuple[str, str], int] = {}
            if tipo == AUTO and any((v.verbo or "") in {"LIBRA", "NIEGA"} for v in verbos):
                pares_mandamiento = asignar_pronunciamiento_mandamiento(
                    verbos, estado.previas, estado.usados
                )

            intereses_mandamiento_emitidos = False
            for verbo in verbos:
                if not verbo.verbo or verbo.verbo_id is None:
                    continue
                # DEMANDA/REFORMA devuelve fragmento="PRETENDE"; CD necesita el texto completo.
                if tipo in {DEMANDA, REFORMA} or (verbo.fragmento or "").strip().upper() == "PRETENDE":
                    ventana = texto_tipo
                elif (
                    tipo == AUTO
                    and verbo.verbo == "REQUIERE"
                    and re.search(r"so\s+pena|desistimiento\s+t[aá]cito", texto_tipo, re.I)
                    and not re.search(r"so\s+pena|desistimiento\s+t[aá]cito", verbo.fragmento or "", re.I)
                ):
                    ventana = texto_tipo
                else:
                    ventana = verbo.fragmento or texto_tipo
                cds = identificar_complementos_directos(
                    tipo,
                    verbo.verbo,
                    ventana,
                    verbo_id=verbo.verbo_id,
                    nombre_pdf=doc.nombre,
                    usar_llm=usar_llm,
                    engine=engine,
                )
                if not cds:
                    sin_clasificar.append(
                        {
                            "motivo": "sin_complemento_directo",
                            "documento": doc.nombre,
                            "tipo": tipo,
                            "verbo": verbo.verbo,
                        }
                    )
                    continue

                for cd in cds:
                    if (
                        cd.texto_libre
                        and not nombre_interviniente
                        and fecha_hit.fecha is None
                        and re.match(
                            r"(?i)^(esperamos haber atendido|cordialmente|atentamente|gracias por su atenci[oó]n)",
                            (cd.complemento or "").strip(),
                        )
                    ):
                        continue
                    ancla = (cd.fragmento or verbo.fragmento or texto or "")[:4000]
                    if cd.texto_libre and cd.complemento:
                        ancla = cd.complemento
                    ant_forzado = pares_mandamiento.get((verbo.verbo, verbo.numeral or ""))
                    ci = identificar_complemento_indirecto(
                        tipo,
                        verbo.verbo,
                        cd.complemento or "",
                        ancla,
                        sujeto=pair.sujeto_nombre,
                        sujeto_id=pair.id_sujeto,
                        tipo_documento_id=tipo_id,
                        verbo_id=verbo.verbo_id,
                        complemento_directo_id=cd.complemento_id,
                        frases_previas=estado.previas,
                        antecedentes_usados=estado.usados,
                        engine=engine,
                        antecedente_forzado=ant_forzado,
                        documento_url=doc.nombre,
                    )

                    # Consolidar intereses moratorios repetitivos en un mismo auto de mandamiento.
                    if (
                        tipo == AUTO
                        and verbo.verbo == "LIBRA"
                        and "MANDAMIENTO DE PAGO" in (cd.complemento or "").upper()
                    ):
                        ci_txt = (ci.texto or "").strip()
                        es_solo_intereses = bool(
                            ci_txt
                            and "$" not in ci_txt
                            and re.search(r"inter[eé]s(?:es)?\s+(?:de\s+mora|moratori)", ci_txt, re.I)
                        )
                        if es_solo_intereses:
                            if intereses_mandamiento_emitidos:
                                continue
                            intereses_mandamiento_emitidos = True
                        clave_l = f"{doc.nombre}|{re.sub(r'\s+', ' ', ci_txt).strip().lower()}"
                        if ci_txt and clave_l in libras_vistas:
                            continue
                        if ci_txt:
                            libras_vistas.add(clave_l)

                    texto_previo = (ci.frase_svp or "").strip()
                    clave_frase = ""
                    if texto_previo:
                        clave_frase = (
                            f"{doc.nombre}|{re.sub(r'\s+', ' ', texto_previo).strip().lower()}"
                        )
                    if clave_frase and clave_frase in frases_vistas:
                        continue
                    if clave_frase:
                        frases_vistas.add(clave_frase)

                    id_local = estado.siguiente_id
                    estado.siguiente_id += 1
                    if ci.antecedente_id is not None:
                        estado.usados.add(int(ci.antecedente_id))
                    estado.previas.append(
                        _as_previa(
                            id_local=id_local,
                            pair=pair,
                            tipo=tipo,
                            tipo_id=tipo_id,
                            verbo=verbo,
                            cd=cd,
                            ci=ci,
                        )
                    )

                    texto_final = (ci.frase_svp or "").strip()
                    if not texto_final:
                        texto_final = (
                            f"{pair.sujeto_nombre} mediante {pair.tipo_documento_nombre}. "
                            f"{verbo.verbo}: {(cd.complemento or '').strip()}"
                        ).strip()
                        if ci.texto:
                            texto_final = f"{texto_final} {ci.texto}".strip()

                    actuaciones.append(
                        ActuacionGeneradaDTO(
                            actuacion_fuente_id=0,
                            id_sujeto=pair.id_sujeto,
                            id_tipo_documento=pair.id_tipo_documento,
                            id_verbo=verbo.verbo_id,
                            id_complemento_directo=cd.complemento_id,
                            id_regla=ci.regla_id,
                            antecedente_id=ci.antecedente_id,
                            complemento_indirecto_text=ci.texto or "",
                            texto_final=texto_final,
                            estado="clasificada_con_regla" if ci.regla_id else "clasificada_sin_regla",
                            confianza_ia=1.0 if not usar_llm else 0.7,
                            id_conector=ci.conector_id,
                            id_local=id_local,
                            nombre_interviniente=nombre_interviniente,
                            fecha_ocurrencia=fecha_hit.fecha,
                            interviniente_rues=rues_meta,
                            trace={
                                "documento": doc.nombre,
                                "tipo_documento": tipo,
                                "verbo": verbo.verbo,
                                "verbo_fuente": getattr(verbo, "fuente", None)
                                or getattr(verbo, "metodo", None),
                                "cd": cd.complemento,
                                "conector": ci.conector or "",
                                "inciso": (cd.numeral or verbo.numeral or "").strip(),
                                "fragmento": (cd.fragmento or verbo.fragmento or ventana or "").strip(),
                                "cd_fuente": cd.fuente,
                                "ci_fuente": ci.fuente,
                                "id_local": id_local,
                                "rule_id": ci.regla_id,
                                "antecedente_id": ci.antecedente_id,
                                "proceso_id": proceso_id,
                                "sujeto_metodo": sujeto_hit.metodo,
                                "sujeto_detectado": sujeto_hit.tipo_sujeto,
                                "fecha_fuente": fecha_hit.fuente,
                                "fecha_metodo": fecha_hit.metodo,
                                "consulta_rues": bool((rues_meta or {}).get("consulta_rues")),
                                "sugerir_crear_interviniente": bool(
                                    (rues_meta or {}).get("sugerir_crear_interviniente")
                                ),
                                "rues_fuente_propuesta": (rues_meta or {}).get("fuente_propuesta"),
                            },
                        )
                    )

    if usar_llm:
        actuaciones = revisar_actuaciones_con_ia(actuaciones, textos_por_documento)
    return actuaciones, sin_clasificar
