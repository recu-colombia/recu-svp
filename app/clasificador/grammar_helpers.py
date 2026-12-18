"""Construcción de predicado y frase (paridad con grammar_engine del clasificador)."""

from __future__ import annotations

import re


def recortar_en_limite(texto: str, max_chars: int) -> str:
    """Recorta sin partir la última palabra ni dejar un resto de una letra."""
    t = re.sub(r"\s+", " ", texto or "").strip()
    if max_chars <= 0 or len(t) <= max_chars:
        return t
    corte = t[:max_chars]
    for sep in (". ", "; ", ": "):
        i = corte.rfind(sep)
        if i >= max(40, max_chars // 3):
            return corte[: i + 1].strip()
    if " " in corte:
        corte = corte.rsplit(" ", 1)[0]
    corte = corte.strip(" \t.;,:-")
    if corte and len(corte.split()[-1]) <= 1 and " " in corte:
        corte = corte.rsplit(" ", 1)[0].strip(" \t.;,:-")
    return corte


def construir_predicado(complemento_directo, conector, complemento_indirecto):
    ci = (complemento_indirecto or "").strip()
    con = (conector or "").strip()
    partes = [(complemento_directo or "").strip()]
    ya_tiene = bool(ci and con and ci.upper().startswith(con.upper()))
    if ci and con and not ya_tiene:
        partes.append(con)
    if ci:
        partes.append(ci)
    return " ".join(parte for parte in partes if parte)


def construir_frase_completa(
    sujeto,
    tipo_documento,
    verbo,
    complemento_directo,
    conector,
    complemento_indirecto,
):
    predicado = construir_predicado(complemento_directo, conector, complemento_indirecto)
    frase = f"{sujeto} MEDIANTE {tipo_documento} {verbo}"
    if predicado:
        frase += f" {predicado}"
    return " ".join(frase.split())
