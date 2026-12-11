"""Construcción de predicado y frase (paridad con grammar_engine del clasificador)."""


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
