"""Cliente HTTP hacia recu-core /expediente-markdown/armar."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


async def armar_markdown_expediente(
    *,
    proceso_id: int,
    archivos: list[dict[str, Any]],
    radicado: str | None = None,
    ocr_fallback: bool = True,
    authorization: str | None = None,
) -> dict[str, Any]:
    settings = get_settings()
    url = f"{settings.core_base_url.rstrip('/')}/expediente-markdown/armar"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if authorization:
        headers["Authorization"] = authorization
    payload = {
        "proceso_id": proceso_id,
        "radicado": radicado,
        "ocr_fallback": ocr_fallback,
        "archivos": archivos,
    }
    async with httpx.AsyncClient(timeout=float(settings.http_timeout)) as client:
        resp = await client.post(url, json=payload, headers=headers)
    if resp.status_code >= 400:
        logger.warning("core markdown HTTP %s: %s", resp.status_code, resp.text[:500])
        raise RuntimeError(f"core markdown respondió {resp.status_code}")
    body = resp.json()
    if not isinstance(body, dict) or not body.get("markdown"):
        raise RuntimeError("core markdown no devolvió markdown")
    return body
