from app.clasificador.grammar_helpers import construir_predicado
from app.clasificador.identificar_complemento_directo import (
    _limpiar_encabezado_auto,
    _limpiar_texto_abierto,
    _partir_pretensiones,
)
from app.clasificador.identificar_complemento_indirecto import extraer_ci_abierto
from app.clasificador.identificar_documento import MEMORIAL, identificar_documento
from app.clasificador.identificar_sujeto import _limpiar_nombre_parte
from app.clasificador.identificar_verbos import (
    _es_cumple_notificacion,
    _falso_positivo_verbo,
    _numeral_omitible,
)
from app.clasificador.pipeline_frases import _bloque_medidas_cautelares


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


def test_partir_pretensiones_separa_ordinales_pegados():
    texto = (
        "PRIMERO: Por la suma de $1.000.000 por concepto de capital del pagaré 1 de agosto de 2025"
        "SEGUNDO: Por los intereses de mora desde agosto de 2025"
        "TERCERO: Por la suma de $2.000.000 por concepto de capital de septiembre de 2025"
        "DUODÉCIMO: Por la suma de $500.000 por concepto de capital."
    )
    partes = _partir_pretensiones(texto)
    etiquetas = [et for et, _ in partes]
    assert "PRIMERO" in etiquetas
    assert "SEGUNDO" in etiquetas
    assert "TERCERO" in etiquetas
    assert "DUODÉCIMO" in etiquetas


def test_bloque_medidas_cautelares_solo_recorta_su_seccion():
    demanda = (
        "I. PRETENSIONES\n"
        "PRIMERO: Librar mandamiento de pago por la suma de $5.000.000.\n"
        "II. HECHOS\n"
        "El demandado incumplió el pago de la obligación.\n"
        "III. MEDIDAS CAUTELARES\n"
        "Solicito decretar el embargo de las cuentas bancarias del demandado.\n"
        "IV. PRUEBAS\n"
        "Factura electrónica.\n"
    )
    bloque = _bloque_medidas_cautelares(demanda)
    assert "embargo de las cuentas bancarias" in bloque
    assert "PRETENSIONES" not in bloque
    assert "Factura electrónica" not in bloque


def test_construir_predicado_omite_conector_cuando_ci_esta_vacio():
    assert construir_predicado("MEDIDA CAUTELAR", "De", "") == "MEDIDA CAUTELAR"
    assert construir_predicado("MEDIDA CAUTELAR", "De", "BANCOLOMBIA") == "MEDIDA CAUTELAR De BANCOLOMBIA"


def test_correo_outlook_de_parte_a_juzgado_es_memorial():
    texto = (
        "Outlook\n"
        "Desde legal@recu.com.co <legal@recu.com.co>\n"
        "Fecha Mié 18/06/2026 11:41 AM\n"
        "Para Juzgado 12 Pequeñas Causas Barranquilla <j12pccba@cendoj.ramajudicial.gov.co>\n"
        "Asunto: Aporta constancia de notificación personal\n"
        "Señor Juez, nos permitimos allegar constancia de notificación realizada al demandado.\n"
    )
    res = identificar_documento("09AportanConstanciaNotificacion.pdf", texto)
    assert res.tipo == MEMORIAL


def test_cumplimiento_requerimiento_se_detecta_como_cumple():
    assert _es_cumple_notificacion(
        "[RECU] 005_05MemorialAllegaCumplimientoRequerimiento.pdf",
        "Señor Juez, allegamos cumplimiento al requerimiento efectuado mediante auto.",
    )


def test_limpiar_texto_abierto_quita_prefijo_numeral_y_pie():
    raw = "2: DECRETAR el avalúo y remate de los bienes. CONSEJO SECCIONAL DE LA JUDICATURA Página 3 de 3"
    limpio = _limpiar_texto_abierto(raw)
    assert limpio == "DECRETAR el avalúo y remate de los bienes."


def test_extraer_ci_abierto_limpia_membrete_oficio():
    raw = (
        "Consejo Superior de la Judicatura Juzgado 12 Civil Municipal OFICIO Nro. 0542 "
        "Comunico a usted que se decretó el embargo de las cuentas bancarias. Página 1 de 1"
    )
    out = extraer_ci_abierto(raw, "PRACTICA MEDIDA CAUTELAR")
    assert out.startswith("Comunico a usted")
    assert "Consejo Superior" not in out
    assert "Página 1 de 1" not in out
