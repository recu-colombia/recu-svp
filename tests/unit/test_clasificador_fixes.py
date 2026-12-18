from app.clasificador.grammar_helpers import construir_predicado, recortar_en_limite
from app.clasificador.identificar_complemento_directo import (
    _es_pretension_util,
    cuerpo_pretensiones,
)
from app.clasificador.identificar_complemento_directo import (
    _limpiar_encabezado_auto,
    _limpiar_texto_abierto,
    _partir_pretensiones,
)
from app.clasificador.identificar_complemento_indirecto import (
    extraer_ci_abierto,
    extraer_ci_medida_acto,
    extraer_motivos_enumerados,
)
from app.clasificador.identificar_documento import MEMORIAL, identificar_documento
from app.clasificador.identificar_sujeto import _limpiar_nombre_parte
from app.clasificador.identificar_verbos import (
    _es_cumple_notificacion,
    _falso_positivo_verbo,
    _numeral_omitible,
    identificar_verbos,
)
from app.clasificador.pipeline_frases import _bloque_medidas_cautelares
from app.clasificador.revision_frases import _aplicar_revision
from app.interfaces.http.v2.schemas import ActuacionGeneradaDTO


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
        "UNDÉCIMO: Por la suma de $100.000 por concepto de capital."
    )
    partes = _partir_pretensiones(texto)
    etiquetas = [et for et, _ in partes]
    assert "PRIMERO" in etiquetas
    assert "SEGUNDO" in etiquetas
    assert "TERCERO" in etiquetas
    assert "DUODÉCIMO" in etiquetas
    assert "UNDÉCIMO" in etiquetas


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


def test_recortar_en_limite_no_parte_palabra():
    texto = (
        "NO SE PROBÓ DENTRO DE LOS ELEMENTOS MATERIALES PROBATORIOS APORTADOS, "
        "NI EN LA CORRESPONDIENTE CONSULTA POR EL CÓDIGO ÚNICO DE FACTURACIÓN "
        "ELECTRÓNICA – CUFE, LA EXISTENCIA DE ESTE TÍTULO VALOR"
    )
    out = recortar_en_limite(texto, 180)
    assert not out.endswith(" E")
    assert " " in out
    assert texto.startswith(out)
    assert out.split()[-1] in texto


def test_pretension_capital_por_valor_sin_simbolo_peso():
    cuerpo = (
        "Se libre Mandamiento de pago por valor de DOCE MILLONES "
        "SETECIENTOS SESENTA Y SIETE MIL CUATROCIENTOS SETENTA Y DOS "
        "PESOS M/CTE por concepto del dinero adeudado de la factura No. FE-816"
    )
    assert _es_pretension_util(cuerpo) is True


def test_partir_pretensiones_capital_pegadas_y_quita_ii():
    demanda = (
        "I. PRETENSIONES\n"
        "PRIMERO: Se libre Mandamiento de pago por valor de DOCE MILLONES "
        "PESOS M/CTE ($12'767.472,oo) por concepto de la factura No. FE-816 que venció el 18 de julio de 2025"
        "SEGUNDO: Se libre Mandamiento de pago por valor de DOS MILLONES "
        "PESOS M/CTE ($2'425.410,oo) por concepto de la factura No. FE-843 que venció el 20 de julio de 2025\n"
        "TERCERO: Se condene a la parte ejecutada al pago de costas y agencias en derecho. II.\n"
        "II. HECHOS\n"
        "El demandado no pagó.\n"
    )
    partes = _partir_pretensiones(cuerpo_pretensiones(demanda))
    cuerpos = [c for _, c in partes]
    assert len(partes) >= 3
    assert any("FE-816" in c for c in cuerpos)
    assert any("FE-843" in c for c in cuerpos)
    costas = next(c for c in cuerpos if "costas" in c.lower())
    assert not costas.rstrip().endswith("II.")
    assert "HECHOS" not in costas


def test_niega_medida_por_oficiar_es_falso_positivo():
    texto = (
        "Antes de decretar la medida, dicha información puede ser adquirida "
        "por el despacho. Se ordena oficiar a las entidades."
    )
    assert _falso_positivo_verbo("NIEGA", texto) is True
    assert _falso_positivo_verbo("DECRETA", "Antes de decretar ofíciese.") is True


def test_archiva_sin_orden_de_archivo_es_falso_positivo():
    assert _falso_positivo_verbo(
        "ARCHIVA",
        "NO TENER EN CUENTA la notificación allegada",
    ) is True
    assert _falso_positivo_verbo(
        "ARCHIVA",
        "Se ordena el archivo de las presentes diligencias, previa anotación",
    ) is False


def test_memorial_cumplimiento_requerimiento_es_cumple():
    hits = identificar_verbos(
        MEMORIAL,
        "Señor Juez, allegamos cumplimiento al requerimiento del auto que nos requirió "
        "so pena de desistimiento tácito.",
        nombre_pdf="[RECU] 005_05MemorialAllegaCumplimientoRequerimiento.pdf",
        usar_llm=False,
    )
    assert hits
    assert hits[0].verbo == "CUMPLE"


def test_requiere_ci_allega_copia_y_no_fuerza_notificar():
    texto = (
        "Se requiere a la parte demandante para que allegue al proceso la copia de la "
        "notificación personal enviada a la demandada, toda vez que la misma no fue aportada, "
        "lo anterior a fin de establecer si la notificación se surtió en debida forma."
    )
    out = extraer_ci_abierto(texto, "SO PENA DE DESISTIMIENTO TÁCITO")
    assert "allegue" in out.lower()
    assert "copia" in out.lower()
    assert "debida forma" in out.lower()
    assert out.upper() != "NOTIFICAR A LA PARTE DEMANDADA"


def test_requiere_ci_notificar_solo_si_esa_es_la_carga():
    texto = "Se requiere a la parte actora para que notifique a la parte demandada."
    out = extraer_ci_abierto(texto, "SO PENA DE DESISTIMIENTO TÁCITO")
    assert out == "NOTIFICAR A LA PARTE DEMANDADA"


def test_medida_ci_conserva_embargo_y_retencion():
    texto = (
        "PRIMERO: DECRETAR MEDIDA CAUTELAR de embargo y retención de dineros de los "
        "dineros que por concepto de cuentas corrientes, de ahorros o CDT posea el demandado "
        "en entidades bancarias, hasta por el valor indicado. "
        "Advirtiéndole que puede hacer uso de lo dispuesto en el inciso 4 del artículo 599."
    )
    out = extraer_ci_medida_acto(texto, "MEDIDA CAUTELAR")
    assert "embargo y retención de dineros" in out.lower()
    assert "cuentas corrientes" in out.lower()
    assert "inciso 4" not in out.lower()


def test_pago_obligacion_ci_trae_titulo_y_no_repite_cd():
    texto = "Solicito el pago de la obligación contenida en el pagaré No. 12345 por $8.500.000."
    out = extraer_ci_abierto(texto, "PAGO DE LA OBLIGACIÓN")
    assert "pagaré" in out.lower() or "12345" in out
    assert out.upper() != "PAGO DE LA OBLIGACIÓN"


def test_motivo_niega_no_corta_existencia():
    texto = (
        "RESUELVE: NIEGA la pretensión porque no se probó dentro de los elementos "
        "materiales probatorios aportados, ni en la correspondiente consulta por el "
        "código único de facturación electrónica – CUFE, la existencia de este título valor."
    )
    out = extraer_motivos_enumerados(texto, verbo="NIEGA", cd="PRETENSIÓN")
    assert "EXISTENCIA DE ESTE" in out.upper()
    assert not out.upper().endswith("EXISTENCIA DE E")


def test_revision_ia_solo_completa_texto_abierto():
    act = ActuacionGeneradaDTO(
        actuacion_fuente_id=0,
        id_sujeto=1,
        id_tipo_documento=1,
        id_verbo=17,
        id_complemento_directo=10,
        id_regla=1,
        antecedente_id=None,
        complemento_indirecto_text="LA EXISTENCIA DE E",
        texto_final="JUEZ MEDIANTE AUTO NIEGA PRETENSIÓN PORQUE LA EXISTENCIA DE E",
        estado="clasificada_con_regla",
        confianza_ia=0.7,
        id_conector=12,
        id_local=1,
        trace={
            "verbo": "NIEGA",
            "tipo_documento": "AUTO",
            "cd": "PRETENSIÓN",
            "documento": "auto.pdf",
        },
    )
    documento = "porque no se probó la existencia de este título valor."
    ok = _aplicar_revision(
        act,
        {"id_local": 1, "cd_abierto": "OTRO CD", "ci": "LA EXISTENCIA DE ESTE TÍTULO VALOR"},
        documento,
    )
    assert ok is not None
    assert ok.texto_final.startswith("JUEZ MEDIANTE AUTO NIEGA")
    assert "PRETENSIÓN" in ok.texto_final
    assert "ESTE TÍTULO VALOR" in ok.texto_final
    assert ok.id_complemento_directo == 10
    assert ok.id_conector == 12
    rechazada = _aplicar_revision(
        act,
        {"id_local": 1, "ci": "texto inventado que no está en el auto"},
        documento,
    )
    assert rechazada is None
