import logging

from fastapi import APIRouter, Header
from sqlalchemy.exc import SQLAlchemyError

from app.application.use_cases.analyze_proceso_use_case import AnalyzeProcesoUseCase
from app.interfaces.http.v2.dependencies import build_analyze_auto_use_case
from app.interfaces.http.v2.schemas import (
    AnalyzeAutoV2Request,
    AnalyzeAutoV2Response,
    AnalyzeProcesoV2Request,
    AnalyzeProcesoV2Response,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v2", tags=["analyze_v2"])


@router.post(
    "/analyze-auto",
    response_model=AnalyzeAutoV2Response,
    deprecated=True,
    summary="LEGACY: preferir /v2/analyze-proceso",
)
async def analyze_auto(payload: AnalyzeAutoV2Request) -> AnalyzeAutoV2Response:
    """Deprecated: el camino activo es /v2/analyze-proceso (sandbox por radicado)."""
    use_case = build_analyze_auto_use_case()
    try:
        return await use_case.execute(payload)
    except SQLAlchemyError as exc:
        # Evita 500 opacos a recu-judicial; el contrato ya contempla estado=error.
        logger.exception(
            "Fallo de base de datos en analyze-auto (proceso_id=%s actuacion_fuente_id=%s)",
            payload.proceso_id,
            payload.actuacion_fuente_id,
        )
        detail = (str(exc) or exc.__class__.__name__).strip().split("\n", 1)[0][:800]
        return AnalyzeAutoV2Response(
            estado="error",
            errores=[f"Error de base de datos (SVP/catalogo/antecedentes): {detail}"],
        )


@router.post("/analyze-proceso", response_model=AnalyzeProcesoV2Response)
async def analyze_proceso(
    payload: AnalyzeProcesoV2Request,
    authorization: str | None = Header(default=None),
) -> AnalyzeProcesoV2Response:
    """Clasifica un expediente: exige markdown (y opcionalmente partes) ya armados por judicial."""
    use_case = AnalyzeProcesoUseCase()
    return await use_case.execute(payload, authorization=authorization)
