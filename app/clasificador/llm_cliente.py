"""Cliente JSON para el clasificador: OpenAI-compatible (OPENAI_API_KEY / OpenRouter)."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.config import get_settings
from app.infrastructure.ai.openai_client_service import OpenAIClientService

logger = logging.getLogger(__name__)

_CLIENT: OpenAIClientService | None = None


def _client() -> OpenAIClientService:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = OpenAIClientService()
    return _CLIENT


def _extraer_json(texto: str) -> dict[str, Any]:
    raw = (texto or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        logger.warning("No se pudo parsear JSON de IA")
        return {}


def completar_json(
    system: str,
    prompt: str,
    *,
    model: str | None = None,
    ollama_url: str | None = None,
    **_kwargs: Any,
) -> dict[str, Any]:
    """Misma firma que el clasificador (ollama_url se ignora; usa OPENAI_*)."""
    _ = ollama_url
    settings = get_settings()
    if not (settings.openai_api_key or "").strip():
        logger.warning("OPENAI_API_KEY vacío; completar_json no llama IA")
        return {}
    model_name = (model or settings.ai_model_cheap or "").strip() or settings.ai_model_cheap
    body = _client().create_chat_completion(
        messages=[
            {"role": "system", "content": system or "Responde solo JSON válido."},
            {"role": "user", "content": prompt},
        ],
        model=model_name,
        max_tokens=settings.ai_max_tokens,
        temperature=settings.ai_temperature,
    )
    if not body:
        return {}
    return _extraer_json(body)
