from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field


class AnalyzeAutoV2Request(BaseModel):
    proceso_id: int
    actuacion_fuente_id: int
    url_auto: str
    modo: Literal["preview", "commit"] = "preview"
    frases_contexto: list[str] = Field(default_factory=list)
    fecha_ocurrencia_referencia: date | None = None


class ActuacionGeneradaDTO(BaseModel):
    actuacion_fuente_id: int
    id_sujeto: int | None
    id_tipo_documento: int | None
    id_verbo: int | None
    id_complemento_directo: int | None
    id_regla: int | None
    antecedente_id: int | None
    complemento_indirecto_text: str
    texto_final: str
    estado: str
    confianza_ia: float
    id_conector: int | None = None
    id_local: int | None = None
    nombre_interviniente: str | None = None
    fecha_ocurrencia: date | None = None
    interviniente_rues: dict | None = None
    trace: dict[str, str | int | float | bool | None] = Field(default_factory=dict)


class AnalyzeAutoV2Response(BaseModel):
    estado: Literal["ok", "partial", "error"]
    actuaciones_generadas: list[ActuacionGeneradaDTO] = Field(default_factory=list)
    sin_clasificar: list[dict[str, str | int | float | None]] = Field(default_factory=list)
    errores: list[str] = Field(default_factory=list)


class AnalyzeProcesoV2Request(BaseModel):
    proceso_id: int
    radicado: str | None = None
    modo: Literal["preview", "commit"] = "preview"
    usar_llm: bool = True
    # Markdown del expediente armado por judicial/core. Obligatorio: SVP solo clasifica.
    markdown: str = Field(..., min_length=1)
    # Acreedor/deudor ya resueltos en judicial (evita callback HTTP a judicial).
    partes_proceso: dict | None = None
    # Actuaciones de ciclos abiertos ya guardadas. El PDF nuevo las usa como antecedente.
    frases_previas: list[dict[str, Any]] | None = None
    antecedentes_usados: list[int] | None = None


class DocumentoInventarioDTO(BaseModel):
    nombre: str
    ruta_relativa: str
    paginas: int


class AnalyzeProcesoV2Response(BaseModel):
    estado: Literal["ok", "partial", "error"]
    proceso_id: int
    documentos: list[DocumentoInventarioDTO] = Field(default_factory=list)
    actuaciones_generadas: list[ActuacionGeneradaDTO] = Field(default_factory=list)
    sin_clasificar: list[dict[str, str | int | float | None]] = Field(default_factory=list)
    errores: list[str] = Field(default_factory=list)
    trace: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
