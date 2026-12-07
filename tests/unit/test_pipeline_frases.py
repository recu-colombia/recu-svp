from app.clasificador.identificar_documento import AUTO, DEMANDA, MEMORIAL
from app.clasificador.pipeline_frases import EstadoFrases, tipos_del_documento


def test_tipos_del_documento_demanda_con_medidas():
    texto = "CAPÍTULO IV\nMEDIDAS CAUTELARES\nSe solicita embargo."
    tipos = tipos_del_documento(DEMANDA, texto)
    assert DEMANDA in tipos
    assert MEMORIAL in tipos


def test_tipos_del_documento_incluye_auto_por_resuelve():
    texto = "RESUELVE: Primero. Decretar el embargo."
    tipos = tipos_del_documento("CONSTANCIA", texto)
    assert AUTO in tipos


def test_estado_frases_ids_locales():
    estado = EstadoFrases()
    assert estado.siguiente_id == 1
    assert estado.previas == []
    assert estado.usados == set()
