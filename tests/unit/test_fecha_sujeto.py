from datetime import date

from app.clasificador.identificar_fecha_actuacion import (
    FUENTE_FIRMA,
    identificar_fecha_actuacion,
)
from app.clasificador.identificar_sujeto import SUJETO_JUEZ, identificar_sujeto
from app.clasificador.pipeline_frases import _sujeto_para_tipo
from app.domain.models import SubjectDocumentPair


def test_fecha_firma_electronica_auto():
    texto = (
        "Juzgado Primero Civil\n"
        "RESUELVE: Decretar el embargo.\n"
        "Documento generado en 17/09/2024 01:14:32 PM\n"
        "Firma electrónica"
    )
    hit = identificar_fecha_actuacion("AUTO", texto, nombre_pdf="01_auto.pdf")
    assert hit.fecha == date(2024, 9, 17)
    assert hit.fuente == FUENTE_FIRMA


def test_sujeto_juez_por_regex_sin_llm():
    texto = (
        "Juzgado 001 Civil del Circuito de Bogotá\n"
        "RESUELVE: Primero. Librar mandamiento de pago."
    )
    hit = identificar_sujeto("AUTO", texto, nombre_pdf="auto.pdf", usar_llm=False)
    assert hit.tipo_sujeto == SUJETO_JUEZ
    assert hit.tipo_sujeto_id == 2


def test_sujeto_para_tipo_prefiere_id():
    pairs = [
        SubjectDocumentPair(0, 1, 1, "INTERVINIENTE", "AUTO"),
        SubjectDocumentPair(1, 2, 1, "JUEZ", "AUTO"),
    ]
    pair = _sujeto_para_tipo("AUTO", pairs, id_sujeto_preferido=2)
    assert pair is not None
    assert pair.id_sujeto == 2
