"""Lógica portada de Clasificador_SVP (identificación determinista)."""

from app.clasificador.identificar_documento import TIPOS_ID, TIPOS_SVP, identificar_documento
from app.clasificador.identificar_verbos import identificar_verbos
from app.clasificador.identificar_complemento_directo import identificar_complementos_directos
from app.clasificador.identificar_complemento_indirecto import (
    identificar_complemento_indirecto,
)
from app.clasificador.identificar_fecha_actuacion import identificar_fecha_actuacion
from app.clasificador.identificar_sujeto import identificar_sujeto
from app.clasificador.pipeline_frases import generar_frases_documentos, tipos_del_documento

__all__ = [
    "TIPOS_ID",
    "TIPOS_SVP",
    "identificar_documento",
    "tipos_del_documento",
    "identificar_verbos",
    "identificar_complementos_directos",
    "identificar_complemento_indirecto",
    "identificar_fecha_actuacion",
    "identificar_sujeto",
    "generar_frases_documentos",
]
