from app.clasificador.identificar_complemento_directo import _limpiar_encabezado_auto
from app.clasificador.identificar_complemento_indirecto import extraer_ci_abierto
from app.clasificador.identificar_sujeto import _limpiar_nombre_parte
from app.clasificador.identificar_verbos import _falso_positivo_verbo, _numeral_omitible


def test_levanta_no_se_decretaron_es_falso_positivo():
    assert _falso_positivo_verbo("LEVANTA", "No se ordena levantar toda vez que no se decretaron medidas.") is True
    assert _falso_positivo_verbo("LEVANTA", "Levantar el embargo sobre la cuenta.") is False


def test_aviso_cinco_y_diez_dias_es_numeral_omitible():
    texto = (
        "Notifíquese al ejecutado informándole que dispone del término de cinco (5) días "
        "para pagar la obligación y diez (10) días para proponer excepciones."
    )
    assert _numeral_omitible(texto) is True


def test_limpiar_nombre_colapsa_sas_duplicado():
    assert _limpiar_nombre_parte("INTELLIGENT CUSTOMER ACQUISITION S.A.S S.A.S") == "INTELLIGENT CUSTOMER ACQUISITION S.A.S"
    assert _limpiar_nombre_parte("INTELLIGENT CUSTOMER ACQUISITION S.A.S. S.A.S.") == "INTELLIGENT CUSTOMER ACQUISITION S.A.S"


def test_extraer_ci_abierto_no_corta_palabra_por_la_mitad():
    out = extraer_ci_abierto("Se procede a ordenar desistimiento tácito del proceso.", "ORDEN")
    assert not out.lower().startswith("r ")


def test_limpiar_encabezado_auto_quita_membrete():
    raw = (
        "RAMA JUDICIAL\n"
        "JUZGADO 17 CIVIL MUNICIPAL DE MEDELLIN\n"
        "RADICADO: 05001400301720260055500\n"
        "DEMANDANTE: ACME S.A.S.\n"
        "Se requiere a la parte demandante para que allegue la copia de la notificación."
    )
    limpio = _limpiar_encabezado_auto(raw)
    assert limpio.startswith("Se requiere")
    assert "JUZGADO 17" not in limpio
