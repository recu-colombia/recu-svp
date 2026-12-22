"""Clasificación SVP por proceso: recibe markdown ya armado y genera frases."""

from __future__ import annotations

import logging

from app.application.services.expediente_md_parser import parsear_expediente_md
from app.application.services.rule_resolver import RuleResolver
from app.clasificador.engine_adapter import CatalogEngineAdapter
from app.clasificador.pipeline_frases import generar_frases_documentos
from app.clasificador.svp_comun import clear_catalog_engine, set_catalog_engine
from app.infrastructure.db.repositories import PostgresCatalogRepository, PostgresRuleRepository
from app.infrastructure.db.session import create_db_engine
from app.interfaces.http.v2.schemas import (
    AnalyzeProcesoV2Request,
    AnalyzeProcesoV2Response,
    DocumentoInventarioDTO,
)

logger = logging.getLogger(__name__)


class AnalyzeProcesoUseCase:
    async def execute(
        self,
        request: AnalyzeProcesoV2Request,
        *,
        authorization: str | None = None,
    ) -> AnalyzeProcesoV2Response:
        logger.info("AnalyzeProceso iniciado. proceso_id=%s", request.proceso_id)
        markdown = (request.markdown or "").strip()
        if not markdown:
            return AnalyzeProcesoV2Response(
                estado="error",
                proceso_id=request.proceso_id,
                errores=["markdown vacío: judicial debe enviar el expediente ya armado."],
            )

        documentos = parsear_expediente_md(markdown)
        inventario = [
            DocumentoInventarioDTO(
                nombre=d.nombre,
                ruta_relativa=d.ruta_relativa,
                paginas=len(d.paginas),
            )
            for d in documentos
        ]
        if not inventario:
            return AnalyzeProcesoV2Response(
                estado="partial",
                proceso_id=request.proceso_id,
                documentos=[],
                errores=["El markdown no tiene bloques ## Documento parseables."],
                sin_clasificar=[
                    {"motivo": "markdown_sin_documentos", "proceso_id": request.proceso_id}
                ],
                trace={"documentos_parseados": 0, "modo": request.modo},
            )

        db_engine = create_db_engine()
        catalog_engine = CatalogEngineAdapter(
            db_engine,
            authorization=authorization,
            partes_proceso=request.partes_proceso,
        )
        catalog_engine.proceso_id = request.proceso_id
        set_catalog_engine(catalog_engine)
        try:
            # Invalidar cache de verbos entre corridas (IDs/schema pueden cambiar).
            import app.clasificador.identificar_verbos as iv

            iv._CATALOGO_CACHE = None
            iv._TODOS_CACHE = None

            catalog_repo = PostgresCatalogRepository(db_engine)
            pairs = catalog_repo.list_subject_document_pairs()
            rule_resolver = RuleResolver(PostgresRuleRepository(db_engine))
            usar_llm = bool(getattr(request, "usar_llm", True))
            actuaciones, sin_clasificar = generar_frases_documentos(
                documentos,
                engine=catalog_engine,
                pairs=pairs,
                rule_resolver=rule_resolver,
                proceso_id=request.proceso_id,
                usar_llm=usar_llm,
                authorization=authorization,
                frases_previas=request.frases_previas,
                antecedentes_usados=request.antecedentes_usados,
            )
        except Exception as exc:
            logger.exception("Fallo clasificación determinista proceso_id=%s", request.proceso_id)
            return AnalyzeProcesoV2Response(
                estado="error",
                proceso_id=request.proceso_id,
                documentos=inventario,
                errores=[f"Error clasificando documentos: {type(exc).__name__}: {exc}"],
            )
        finally:
            clear_catalog_engine()

        estado = "ok" if actuaciones else "partial"
        return AnalyzeProcesoV2Response(
            estado=estado,
            proceso_id=request.proceso_id,
            documentos=inventario,
            actuaciones_generadas=actuaciones,
            errores=[] if actuaciones else ["Ninguna frase pudo clasificarse."],
            sin_clasificar=sin_clasificar,
            trace={
                "documentos_parseados": len(inventario),
                "frases": len(actuaciones),
                "modo": request.modo,
                "usar_llm": bool(getattr(request, "usar_llm", True)),
                "partes_proceso_recibidas": bool(request.partes_proceso),
                "frases_previas": len(request.frases_previas or []),
                "clasificacion_pendiente": False,
            },
        )
