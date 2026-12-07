"""Lookups de interviniente/juzgado/partes vía recu-judicial (que consulta core)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


def _headers(authorization: str | None = None) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if authorization:
        auth = authorization.strip()
        headers["Authorization"] = auth if auth.lower().startswith("bearer ") else f"Bearer {auth}"
    return headers


def partes_del_proceso(
    proceso_id: int,
    *,
    authorization: str | None = None,
) -> dict[str, Any] | None:
    settings = get_settings()
    base = (settings.judicial_base_url or "").rstrip("/")
    if not base or proceso_id <= 0:
        return None
    url = f"{base}/api/v1/svp/procesos/{int(proceso_id)}/partes"
    try:
        with httpx.Client(timeout=float(settings.http_timeout)) as client:
            resp = client.get(url, headers=_headers(authorization))
        if resp.status_code >= 400:
            logger.warning("judicial partes HTTP %s: %s", resp.status_code, resp.text[:300])
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except Exception:
        logger.exception("Fallo consultando partes proceso_id=%s", proceso_id)
        return None


def buscar_interviniente(
    *,
    numero_documento: str | None = None,
    nombre: str | None = None,
    proceso_id: int | None = None,
    authorization: str | None = None,
) -> dict[str, Any] | None:
    settings = get_settings()
    base = (settings.judicial_base_url or "").rstrip("/")
    if not base:
        return None
    url = f"{base}/api/v1/svp/buscar-interviniente"
    payload = {
        "numero_documento": numero_documento,
        "nombre": nombre,
        "proceso_id": proceso_id,
    }
    try:
        with httpx.Client(timeout=float(settings.http_timeout)) as client:
            resp = client.post(url, json=payload, headers=_headers(authorization))
        if resp.status_code >= 400:
            logger.warning("judicial buscar-interviniente HTTP %s", resp.status_code)
            return None
        data = resp.json()
        if not isinstance(data, dict) or not data.get("encontrado"):
            return None
        hit = data.get("interviniente")
        return hit if isinstance(hit, dict) else None
    except Exception:
        logger.exception("Fallo buscar-interviniente")
        return None


def buscar_juzgado(
    nombre: str,
    *,
    authorization: str | None = None,
) -> dict[str, Any] | None:
    settings = get_settings()
    base = (settings.judicial_base_url or "").rstrip("/")
    if not base or not (nombre or "").strip():
        return None
    url = f"{base}/api/v1/svp/buscar-juzgado"
    try:
        with httpx.Client(timeout=float(settings.http_timeout)) as client:
            resp = client.post(
                url,
                json={"nombre": nombre},
                headers=_headers(authorization),
            )
        if resp.status_code >= 400:
            logger.warning("judicial buscar-juzgado HTTP %s", resp.status_code)
            return None
        data = resp.json()
        if not isinstance(data, dict) or not data.get("encontrado"):
            return None
        hit = data.get("juzgado")
        return hit if isinstance(hit, dict) else None
    except Exception:
        logger.exception("Fallo buscar-juzgado")
        return None
