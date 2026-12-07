"""Clasificación SVP por proceso: corpus RECU → markdown en core → frases."""

from __future__ import annotations

import logging

from app.application.services.expediente_md_parser import parsear_expediente_md
from app.application.services.rule_resolver import RuleResolver
from app.clasificador.engine_adapter import CatalogEngineAdapter
from app.clasificador.pipeline_frases import generar_frases_documentos
from app.clasificador.svp_comun import clear_catalog_engine, set_catalog_engine
from app.infrastructure.db.repositories import PostgresCatalogRepository, PostgresRuleRepository
from app.infrastructure.db.session import create_db_engine
from app.infrastructure.http.core_markdown_client import armar_markdown_expediente
from app.infrastructure.http.judicial_corpus_client import listar_archivos_recu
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
        try:
            archivos = await listar_archivos_recu(
                proceso_id=request.proceso_id,
                authorization=authorization,
            )
        except Exception as exc:
            logger.exception("No se pudo listar corpus RECU proceso_id=%s", request.proceso_id)
            return AnalyzeProcesoV2Response(
                estado="error",
                proceso_id=request.proceso_id,
                errores=[f"Error listando corpus RECU: {exc}"],
            )

        if not archivos:
            return AnalyzeProcesoV2Response(
                estado="partial",
                proceso_id=request.proceso_id,
                errores=["No hay archivos RECU para este proceso."],
                sin_clasificar=[{"motivo": "corpus_recu_vacio", "proceso_id": request.proceso_id}],
            )

        payload_archivos = [
            {
                "drive_file_id": a.get("drive_file_id"),
                "nombre": a.get("nombre"),
                "ruta_relativa": a.get("nombre"),
            }
            for a in archivos
            if a.get("drive_file_id")
        ]
        if not payload_archivos:
            return AnalyzeProcesoV2Response(
                estado="partial",
                proceso_id=request.proceso_id,
                errores=["Los archivos RECU no tienen drive_file_id."],
                sin_clasificar=[
                    {"motivo": "sin_drive_file_id", "proceso_id": request.proceso_id}
                ],
            )

        try:
            armado = await armar_markdown_expediente(
                proceso_id=request.proceso_id,
                archivos=payload_archivos,
                radicado=request.radicado,
                ocr_fallback=request.ocr_fallback,
                authorization=authorization,
            )
        except Exception as exc:
            logger.exception("Fallo markdown core proceso_id=%s", request.proceso_id)
            return AnalyzeProcesoV2Response(
                estado="error",
                proceso_id=request.proceso_id,
                errores=[f"Error armando markdown en core: {exc}"],
            )

        markdown = str(armado.get("markdown") or "")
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
                trace={
                    "archivos_recu": len(archivos),
                    "archivos_con_drive": len(payload_archivos),
                },
            )

        db_engine = create_db_engine()
        catalog_engine = CatalogEngineAdapter(db_engine, authorization=authorization)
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
            )
        except Exception as exc:
            logger.exception("Fallo clasificación determinista proceso_id=%s", request.proceso_id)
            return AnalyzeProcesoV2Response(
                estado="error",
                proceso_id=request.proceso_id,
                documentos=inventario,
                errores=[f"Error clasificando documentos: {exc}"],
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
                "archivos_recu": len(archivos),
                "archivos_con_drive": len(payload_archivos),
                "documentos_parseados": len(inventario),
                "frases": len(actuaciones),
                "archivos_ok_core": armado.get("archivos_ok"),
                "archivos_error_core": armado.get("archivos_error"),
                "modo": request.modo,
                "usar_llm": bool(getattr(request, "usar_llm", True)),
                "clasificacion_pendiente": False,
            },
        )
