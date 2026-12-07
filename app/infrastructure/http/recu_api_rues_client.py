"""Cliente HTTP hacia recu-api POST /patrimonio/rues/consultar."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

_SERVICE_SUB = "recu-svp-nuevo-rues"


def _mint_service_token() -> str | None:
    settings = get_settings()
    secret = (getattr(settings, "jwt_secret_key", None) or "").strip()
    if not secret:
        return None
    try:
        import jwt as pyjwt
    except ImportError:
        logger.warning("PyJWT no instalado; no se puede mint JWT para recu-api")
        return None
    algo = (getattr(settings, "jwt_algorithm", None) or "HS256").strip() or "HS256"
    now = datetime.now(timezone.utc)
    payload = {
        "sub": _SERVICE_SUB,
        "user_id": _SERVICE_SUB,
        "service_id": _SERVICE_SUB,
        "actor_type": "service",
        "type": "service",
        "iss": (getattr(settings, "jwt_issuer", None) or "recu-gateway").strip()
        or "recu-gateway",
        "iat": now,
        "exp": now + timedelta(hours=8),
    }
    token = pyjwt.encode(payload, secret, algorithm=algo)
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return token


def _authorization_header(authorization: str | None = None) -> str | None:
    raw = (authorization or "").strip()
    if raw:
        return raw if raw.lower().startswith("bearer ") else f"Bearer {raw}"
    settings = get_settings()
    static = (getattr(settings, "recu_api_bearer_token", None) or "").strip()
    if static:
        return static if static.lower().startswith("bearer ") else f"Bearer {static}"
    minted = _mint_service_token()
    if minted:
        return f"Bearer {minted}"
    return None


def consultar_rues_por_documento(
    numero_documento: str,
    *,
    authorization: str | None = None,
) -> dict[str, Any]:
    """
    Llama a recu-api. No inserta nada.

    Retorno normalizado:
      success, status_code, data (payload RUES), error
    """
    doc = (numero_documento or "").strip()
    if not doc:
        return {
            "success": False,
            "status_code": 422,
            "data": None,
            "error": "numero_documento vacío",
        }

    settings = get_settings()
    base = (getattr(settings, "recu_api_base_url", None) or "").rstrip("/")
    if not base:
        return {
            "success": False,
            "status_code": 503,
            "data": None,
            "error": "RECU_API_URL no configurada",
        }

    url = f"{base}/patrimonio/rues/consultar"
    headers: dict[str, str] = {"Content-Type": "application/json"}
    auth = _authorization_header(authorization)
    if auth:
        headers["Authorization"] = auth

    timeout = float(getattr(settings, "http_timeout", 60) or 60)
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, json={"numero_documento": doc}, headers=headers)
    except Exception as exc:
        logger.exception("Fallo HTTP RUES recu-api doc=%s", doc)
        return {
            "success": False,
            "status_code": 502,
            "data": None,
            "error": str(exc),
        }

    if resp.status_code >= 400:
        logger.warning("recu-api RUES HTTP %s: %s", resp.status_code, resp.text[:400])
        return {
            "success": False,
            "status_code": resp.status_code,
            "data": None,
            "error": resp.text[:400],
        }

    try:
        body = resp.json()
    except Exception:
        return {
            "success": False,
            "status_code": resp.status_code,
            "data": None,
            "error": "respuesta no JSON",
        }

    if not isinstance(body, dict):
        return {
            "success": False,
            "status_code": resp.status_code,
            "data": None,
            "error": "respuesta inválida",
        }

    return {
        "success": bool(body.get("success", True)),
        "status_code": int(body.get("status_code") or resp.status_code),
        "data": body.get("data"),
        "error": None,
    }
