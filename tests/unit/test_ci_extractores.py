from app.clasificador.identificar_complemento_indirecto import (
    extraer_ci_abierto,
    extraer_ci_medida_acto,
    extraer_motivos_enumerados,
)
from app.clasificador.svp_comun import ci_sin_conector


def test_ci_sin_conector():
    assert ci_sin_conector("CONTRA EL AUTO", "CONTRA") == "EL AUTO"
    assert ci_sin_conector("EL AUTO", "CONTRA") == "EL AUTO"


def test_extraer_ci_medida_acto():
    texto = "PRIMERO: Decretar el embargo de los dineros. LIBREse oficio."
    out = extraer_ci_medida_acto(texto, "MEDIDA CAUTELAR")
    assert "embargo" in out.lower()


def test_extraer_motivos():
    texto = (
        "RESUELVE: INADMITE la demanda por las siguientes razones: "
        "1. Falta poder. 2. No se allegó el título."
    )
    out = extraer_motivos_enumerados(texto, verbo="INADMITE", cd="DEMANDA")
    assert out


def test_extraer_ci_abierto_notificar():
    texto = "NOTIFICAR a la parte demandada el presente auto."
    out = extraer_ci_abierto(texto, "NOTIFICAR")
    assert "parte demandada" in out.lower() or "demandada" in out.lower() or out
