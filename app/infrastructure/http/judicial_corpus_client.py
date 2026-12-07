"""Cliente HTTP hacia recu-judicial corpus RECU."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


async def listar_archivos_recu(
    *,
    proceso_id: int,
    authorization: str | None = None,
) -> list[dict[str, Any]]:
    settings = get_settings()
    url = (
        f"{settings.judicial_base_url.rstrip('/')}"
        f"/api/v1/svp/procesos/{proceso_id}/archivos-recu"
    )
    headers: dict[str, str] = {}
    if authorization:
        headers["Authorization"] = authorization
    async with httpx.AsyncClient(timeout=float(settings.http_timeout)) as client:
        resp = await client.get(url, headers=headers)
    if resp.status_code >= 400:
        logger.warning("judicial corpus HTTP %s: %s", resp.status_code, resp.text[:500])
        raise RuntimeError(f"judicial corpus respondió {resp.status_code}")
    body = resp.json()
    archivos = body.get("archivos") if isinstance(body, dict) else None
    if not isinstance(archivos, list):
        return []
    return [a for a in archivos if isinstance(a, dict)]
