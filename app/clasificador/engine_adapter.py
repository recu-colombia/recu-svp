"""Engine compatible con SimpleGrammarEngine para catálogo y encadenamiento (solo lectura)."""

from __future__ import annotations

import logging
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.application.services.pattern_fragment_builder import (
    PatternFragmentBuilder,
    normalize_pattern_code,
)
from app.application.services.rule_resolver import RuleResolver
from app.config import get_settings
from app.domain.models import AntecedentOption, RuleMatch
from app.infrastructure.db.repositories import PostgresRuleRepository

logger = logging.getLogger(__name__)


class _DictCursor:
    def __init__(self, engine: Engine, schema: str) -> None:
        self._engine = engine
        self._schema = schema
        self._rows: list[dict[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> None:
        sql_n = self._rewrite_schema(sql)
        sql_n, bound = self._bind_params(sql_n, params)
        with self._engine.connect() as conn:
            result = conn.execute(text(sql_n), bound)
            self._rows = [dict(row) for row in result.mappings()]

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def _rewrite_schema(self, sql: str) -> str:
        if self._schema == "svp":
            return sql
        return re.sub(r"\bsvp\.", f"{self._schema}.", sql)

    @staticmethod
    def _bind_params(sql: str, params: Any) -> tuple[str, dict[str, Any]]:
        if params is None:
            return sql, {}
        if isinstance(params, dict):
            return sql, params
        if not isinstance(params, (list, tuple)):
            params = (params,)
        bound: dict[str, Any] = {}
        out: list[str] = []
        i = 0
        idx = 0
        while i < len(sql):
            if sql[i] == "%" and i + 1 < len(sql) and sql[i + 1] == "s":
                key = f"p{idx}"
                out.append(f":{key}")
                bound[key] = params[idx] if idx < len(params) else None
                idx += 1
                i += 2
                continue
            out.append(sql[i])
            i += 1
        return "".join(out), bound


class CatalogEngineAdapter:
    """Suficiente para verbos/CD/CI del clasificador con frases_previas en memoria."""

    def __init__(
        self,
        engine: Engine,
        *,
        authorization: str | None = None,
        partes_proceso: dict[str, Any] | None = None,
    ) -> None:
        self._engine = engine
        self._schema = get_settings().db_schema
        self.cursor = _DictCursor(engine, self._schema)
        self.proceso_id = None
        self.authorization = authorization
        self._partes_proceso = partes_proceso if isinstance(partes_proceso, dict) else None
        self._conectores: dict[int, str] = {}
        self._nombres: dict[tuple[str, int], str] = {}
        self._cache_ci_abierto: dict[int, dict[str, Any]] = {}
        self._patron_id_to_code: dict[int, str] = {}
        self._pattern_builder = PatternFragmentBuilder()
        self._rule_resolver = RuleResolver(PostgresRuleRepository(engine))
        self._cargar_patrones()
        self._cargar_conectores()

    def _cargar_patrones(self) -> None:
        query = text(f"""
            SELECT id, codigo FROM {self._schema}.patrones_concatenacion
            """)
        with self._engine.connect() as conn:
            try:
                rows = list(conn.execute(query).mappings())
            except Exception:
                logger.exception("No se pudieron cargar patrones_concatenacion")
                rows = []
        by_code: dict[str, int] = {}
        for row in rows:
            code = str(row.get("codigo") or "").strip()
            pid = int(row["id"])
            self._patron_id_to_code[pid] = code
            if code:
                by_code[code] = pid
        self.PATRON_CD_ONLY = by_code.get("CD_ONLY")
        self.PATRON_VERB_CD = by_code.get("VERB_CD")
        self.PATRON_SUBJECT_VERB_CD = by_code.get("SUBJECT_VERB_CD")
        self.PATRON_FULL_PHRASE = by_code.get("FULL_PHRASE")
        self.PATRON_VERB_CD_CONNECTOR_CI = by_code.get("VERB_CD_CONNECTOR_CI")
        self.PATRON_CD_CONNECTOR_CI = by_code.get("CD_CONNECTOR_CI")
        self.PATRON_CONNECTOR_CI = by_code.get("CONNECTOR_CI")

    def _cargar_conectores(self) -> None:
        query = text(f"SELECT id, nombre FROM {self._schema}.tipos_conectores")
        with self._engine.connect() as conn:
            try:
                rows = list(conn.execute(query).mappings())
            except Exception:
                logger.exception("No se pudieron cargar tipos_conectores")
                rows = []
        self._conectores = {int(r["id"]): str(r.get("nombre") or "") for r in rows}

    def get_conector(self, conector_id: int | None) -> str:
        if conector_id is None:
            return ""
        if int(conector_id) in self._conectores:
            return self._conectores[int(conector_id)] or ""
        return ""

    def get_complementos_directos_by_verbo(self, verbo_id: int) -> list[dict[str, Any]]:
        query = text(f"""
            SELECT
              tcd.id AS id,
              tcd.nombre AS nombre,
              COALESCE(rvc.complemento_directo_texto_abierto, FALSE)
                AS permite_texto_abierto_directo,
              COALESCE(tcd.permite_texto_abierto_complemento_indirecto, FALSE)
                AS permite_texto_abierto_complemento_indirecto
            FROM {self._schema}.relacion_verbo_complemento_directo rvc
            JOIN {self._schema}.tipos_complementos_directos tcd
              ON tcd.id = rvc.id_complemento
            WHERE rvc.id_verbo = :vid
            ORDER BY tcd.id
            """)
        with self._engine.connect() as conn:
            try:
                rows = list(conn.execute(query, {"vid": verbo_id}).mappings())
            except Exception:
                logger.exception("Error listando CD por verbo=%s", verbo_id)
                return []
        return [dict(r) for r in rows]

    def check_complemento_indirecto_texto_abierto(
        self, complemento_directo_id: int | None
    ) -> dict[str, Any]:
        if complemento_directo_id is None:
            return {"permite_texto_abierto_complemento_indirecto": False, "conector_id": None}
        cached = self._cache_ci_abierto.get(int(complemento_directo_id))
        if cached is not None:
            return cached
        query = text(f"""
            SELECT
              permite_texto_abierto_complemento_indirecto,
              id_conector AS conector_id
            FROM {self._schema}.tipos_complementos_directos
            WHERE id = :cid
            """)
        with self._engine.connect() as conn:
            try:
                row = conn.execute(query, {"cid": complemento_directo_id}).mappings().first()
            except Exception:
                logger.exception("Error flags CI abierto cd=%s", complemento_directo_id)
                row = None
        if row:
            out = {
                "permite_texto_abierto_complemento_indirecto": bool(
                    row.get("permite_texto_abierto_complemento_indirecto", False)
                ),
                "conector_id": row.get("conector_id"),
            }
        else:
            out = {"permite_texto_abierto_complemento_indirecto": False, "conector_id": None}
        self._cache_ci_abierto[int(complemento_directo_id)] = out
        return out

    def get_reglas_gramaticales_por_elementos(
        self,
        tipo_documento_id=None,
        verbo_id=None,
        complemento_directo_id=None,
        sujeto_id=None,
    ) -> list[dict[str, Any]]:
        _ = sujeto_id
        matches = self._rule_resolver.resolve(
            tipo_documento_id=tipo_documento_id,
            verbo_id=verbo_id,
            complemento_directo_id=complemento_directo_id,
        )
        # Enriquecer con id_conector / id_patron desde BD (RuleMatch no siempre trae ids).
        out: list[dict[str, Any]] = []
        for m in matches:
            enriched = self._regla_dict_desde_match(m)
            if enriched:
                out.append(enriched)
        return out

    def _regla_dict_desde_match(self, m: RuleMatch) -> dict[str, Any] | None:
        query = text(f"""
            SELECT
              rg.id,
              rg.id_conector,
              rg.id_patron_concatenacion,
              rg.cierra_ciclo,
              rg.prioridad,
              rg.id_disparador_tipo_documento,
              rg.id_disparador_verbo,
              rg.id_disparador_complemento_directo,
              rg.id_buscar_antecedente_verbo,
              rg.id_buscar_antecedente_tipo_documento,
              rg.id_buscar_antecedente_complemento_directo,
              rg.buscar_antecedente_por_complemento_texto
            FROM {self._schema}.reglas_gramaticales_encadenamiento rg
            WHERE rg.id = :rid
            """)
        with self._engine.connect() as conn:
            try:
                row = conn.execute(query, {"rid": m.rule_id}).mappings().first()
            except Exception:
                logger.exception("Error cargando regla id=%s", m.rule_id)
                return None
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "conector_id": row.get("id_conector"),
            "patron_concatenacion_id": row.get("id_patron_concatenacion"),
            "cierra_ciclo": bool(row.get("cierra_ciclo", False)),
            "prioridad": int(row.get("prioridad") or 9999),
            "disparador_tipo_documento_id": row.get("id_disparador_tipo_documento"),
            "disparador_verbo_id": row.get("id_disparador_verbo"),
            "disparador_complemento_directo_id": row.get("id_disparador_complemento_directo"),
            "buscar_antecedente_por_verbo_id": row.get("id_buscar_antecedente_verbo"),
            "buscar_antecedente_por_tipo_documento_id": row.get(
                "id_buscar_antecedente_tipo_documento"
            ),
            "buscar_antecedente_por_complemento_directo_id": row.get(
                "id_buscar_antecedente_complemento_directo"
            ),
            "buscar_antecedente_por_complemento_texto": row.get(
                "buscar_antecedente_por_complemento_texto"
            ),
        }

    def get_complemento_indirecto(self, **_kwargs: Any) -> list[dict[str, Any]]:
        # El pipeline pasa frases_previas; no busca en BD aquí.
        return [{"texto": "", "antecedente_id": None}]

    def partes_del_proceso(self, proceso_id: int | None) -> dict[str, Any] | None:
        if self._partes_proceso is not None:
            return self._partes_proceso
        if proceso_id is None:
            return None
        from app.infrastructure.http.judicial_catalog_client import (
            partes_del_proceso as _partes_http,
        )

        return _partes_http(int(proceso_id), authorization=self.authorization)

    @staticmethod
    def _match_interviniente_en_partes(
        *,
        nombre: str | None,
        partes_proceso: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if not partes_proceso or not (nombre or "").strip():
            return None
        obj = re.sub(r"\s+", " ", (nombre or "").strip().lower())
        if len(obj) < 5:
            return None
        candidatos: list[dict[str, Any]] = []
        for key in ("acreedor", "deudor"):
            fila = partes_proceso.get(key)
            if isinstance(fila, dict) and fila.get("id") is not None:
                candidatos.append(fila)
        for key in ("acreedores", "deudores"):
            for fila in partes_proceso.get(key) or []:
                if isinstance(fila, dict) and fila.get("id") is not None:
                    candidatos.append(fila)
        for c in candidatos:
            pn = re.sub(r"\s+", " ", str(c.get("nombre") or "").strip().lower())
            if not pn:
                continue
            if obj == pn or (len(obj) >= 6 and (obj in pn or pn in obj)):
                return {
                    "id": int(c["id"]),
                    "nombre": c.get("nombre"),
                    "fuente": "partes_proceso",
                }
        return None

    def buscar_interviniente_catalogo(
        self,
        *,
        numero_documento: str | None = None,
        nombre: str | None = None,
        partes_proceso: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Prefiere partes ya enviadas; solo llama a judicial si hace falta (p. ej. por documento)."""
        partes = partes_proceso if isinstance(partes_proceso, dict) else self._partes_proceso
        local = self._match_interviniente_en_partes(nombre=nombre, partes_proceso=partes)
        if local:
            return local
        # Sin documento no hay lookup remoto útil más allá de partes.
        if not (numero_documento or "").strip():
            return None
        from app.infrastructure.http.judicial_catalog_client import (
            buscar_interviniente as _buscar_http,
        )

        pid = self.proceso_id
        return _buscar_http(
            numero_documento=numero_documento,
            nombre=nombre,
            proceso_id=int(pid) if pid is not None else None,
            authorization=self.authorization,
        )

    def buscar_juzgado_catalogo(self, nombre: str) -> dict[str, Any] | None:
        local = self._buscar_juzgado_local(nombre)
        if local:
            return local
        from app.infrastructure.http.judicial_catalog_client import (
            buscar_juzgado as _buscar_http,
        )

        return _buscar_http(nombre, authorization=self.authorization)

    def _buscar_juzgado_local(self, nombre: str) -> dict[str, Any] | None:
        """Consulta catalogo_juzgado en la misma DB (evita callback HTTP a judicial)."""
        nom = (nombre or "").strip()
        if not nom:
            return None
        schema = (get_settings().judicial_db_schema or "public").strip() or "public"
        tabla = f"{schema}.catalogo_juzgado"
        plano = re.sub(r"\s+", " ", nom.lower())
        m = re.search(r"juzgado\s+(\d{1,3})\b", plano) or re.search(
            r"\bcivil\s+(\d{1,3})\b", plano
        )
        num = int(m.group(1)) if m else None
        try:
            with self._engine.connect() as conn:
                rows: list[dict[str, Any]] = []
                if num is not None:
                    result = conn.execute(
                        text(
                            f"SELECT id, nombre, correo, codigo_despacho_12, numero_juzgado "
                            f"FROM {tabla} WHERE activo IS TRUE AND numero_juzgado = :num "
                            f"ORDER BY id LIMIT 20"
                        ),
                        {"num": num},
                    )
                    rows = [dict(r) for r in result.mappings()]
                if not rows:
                    result = conn.execute(
                        text(
                            f"SELECT id, nombre, correo, codigo_despacho_12, numero_juzgado "
                            f"FROM {tabla} WHERE activo IS TRUE AND nombre ILIKE :like "
                            f"ORDER BY id LIMIT 12"
                        ),
                        {"like": f"%{nom[:60]}%"},
                    )
                    rows = [dict(r) for r in result.mappings()]
        except Exception as exc:
            logger.debug("juzgado local no disponible: %s", exc)
            return None
        if not rows:
            return None
        mejor = rows[0]
        for row in rows:
            pn = re.sub(r"\s+", " ", str(row.get("nombre") or "").lower())
            if plano == pn:
                mejor = row
                break
            if num is not None and row.get("numero_juzgado") == num:
                mejor = row
        return {
            "id": int(mejor["id"]),
            "nombre": mejor.get("nombre"),
            "correo": mejor.get("correo"),
            "codigo": mejor.get("codigo_despacho_12"),
            "numero_juzgado": mejor.get("numero_juzgado"),
            "fuente": "catalogo_juzgado_local",
        }

    @staticmethod
    def _nombre_interviniente(row: dict[str, Any]) -> str:
        for key in (
            "nombre_completo",
            "razon_social",
            "nombre",
            "primer_nombre",
        ):
            val = row.get(key)
            if val:
                return str(val)
        return ""

    def _lookup_name(self, table: str, row_id: int | None) -> str:
        if row_id is None:
            return ""
        key = (table, int(row_id))
        if key in self._nombres:
            return self._nombres[key]
        allowed = {
            "tipos_verbos": "tipos_verbos",
            "tipos_documentos": "tipos_documentos",
            "tipos_complementos_directos": "tipos_complementos_directos",
        }
        if table not in allowed:
            return ""
        query = text(f"SELECT nombre FROM {self._schema}.{table} WHERE id = :id")
        with self._engine.connect() as conn:
            try:
                row = conn.execute(query, {"id": row_id}).mappings().first()
            except Exception:
                row = None
        nombre = str(row["nombre"]) if row and row.get("nombre") else ""
        self._nombres[key] = nombre
        return nombre

    def _obtener_complemento_directo_texto(self, f: dict[str, Any]) -> str:
        texto = (f.get("complemento_directo_text") or "").strip()
        if texto:
            return texto
        if f.get("complemento_directo"):
            return str(f.get("complemento_directo") or "").strip()
        cd_id = f.get("complemento_directo_id")
        if cd_id is not None:
            return self._lookup_name("tipos_complementos_directos", int(cd_id))
        return ""

    def _procesar_patron_concatenacion(
        self,
        patron_concatenacion,
        frases_previas,
        conector,
        complemento_directo_id_actual=None,
    ) -> list[dict[str, Any]]:
        code = self._patron_id_to_code.get(int(patron_concatenacion)) if patron_concatenacion else None
        if not code:
            # Compatibilidad si llega el id numérico 1..7
            code = normalize_pattern_code(str(patron_concatenacion) if patron_concatenacion else None)
        rule = RuleMatch(
            rule_id=0,
            pattern_code=code or "DEFAULT",
            conector_text=conector or "",
            cierra_ciclo=False,
            prioridad=0,
        )
        opciones: list[dict[str, Any]] = []
        for f in frases_previas or []:
            aid = f.get("id") or f.get("actuacion_id")
            candidate = AntecedentOption(
                antecedente_id=int(aid) if aid is not None else None,
                source_regla_id=0,
                id_tipo_documento=f.get("tipo_documento_id") or f.get("id_tipo_documento"),
                tipo_documento=f.get("tipo_documento")
                or self._lookup_name("tipos_documentos", f.get("tipo_documento_id")),
                id_verbo=f.get("verbo_id") or f.get("id_verbo"),
                verbo=f.get("verbo") or self._lookup_name("tipos_verbos", f.get("verbo_id")),
                id_complemento_directo=f.get("complemento_directo_id")
                or f.get("id_complemento_directo"),
                complemento_directo=self._obtener_complemento_directo_texto(f),
                id_conector=f.get("conector_id") or f.get("id_conector"),
                conector=self.get_conector(f.get("conector_id") or f.get("id_conector")),
                complemento_indirecto=f.get("complemento_indirecto_text")
                or f.get("complemento_indirecto")
                or "",
            )
            texto, ant = self._pattern_builder.build_fragment(
                rule=rule,
                candidate=candidate,
                complemento_directo_id_actual=complemento_directo_id_actual,
            )
            opciones.append({"texto": texto or "", "antecedente_id": ant})
        return opciones
