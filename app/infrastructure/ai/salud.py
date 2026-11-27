"""Sonda en vivo de los dos modelos del SVP."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

_CACHE_S = 20.0
_FORZAR_S = 8.0
_TIMEOUT_S = 8.0
_SECRET = re.compile(r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+\S+)", re.IGNORECASE)

_cache: Optional[dict] = None
_cache_at = 0.0
_last_forzar = 0.0
_lock = asyncio.Lock()


def limpiar_cache() -> None:
    global _cache, _cache_at, _last_forzar
    _cache = None
    _cache_at = 0.0
    _last_forzar = 0.0


def explicar_fallo_proveedor(status: int, cuerpo: str) -> str:
    mensaje = _limpiar(_mensaje_cuerpo(cuerpo))
    bajo = mensaje.lower()
    if status in {401, 403} or "invalid api key" in bajo or "user not found" in bajo:
        base = "La clave no fue aceptada."
    elif status == 402 or any(pista in bajo for pista in ("insufficient", "credit", "payment", "quota")):
        base = "La cuenta no tiene crédito o cupo para esta llamada."
    elif status == 429 or "rate limit" in bajo:
        base = "El proveedor limitó las llamadas por cupo o frecuencia."
    elif status == 404 or "no endpoints found" in bajo or _modelo_no_disponible(bajo):
        base = "Ese modelo no está disponible en el proveedor."
    elif status >= 500 or status == 0:
        base = "El proveedor falló al atender la llamada."
    else:
        base = f"El proveedor rechazó la llamada (HTTP {status})."
    if mensaje and mensaje.lower() not in base.lower():
        return _limpiar(f"{base} {mensaje}")[:500]
    return base


async def sondear_svp(*, forzar: bool = False, poster=None, catalogo=None) -> dict:
    global _cache, _cache_at, _last_forzar
    async with _lock:
        ahora = time.monotonic()
        if _cache and not forzar and ahora - _cache_at < _CACHE_S:
            data = copy.deepcopy(_cache)
            data["desde_cache"] = True
            return data
        if _cache and forzar and ahora - _last_forzar < _FORZAR_S:
            data = copy.deepcopy(_cache)
            data["desde_cache"] = True
            data["avisos"] = list(data.get("avisos") or []) + [
                "Acabas de comprobar. Espera unos segundos para repetir la llamada."
            ]
            return data
        if forzar:
            _last_forzar = ahora

        specs = catalogo if catalogo is not None else _catalogo()
        grupos = _agrupar(specs)
        if poster is None:
            async with httpx.AsyncClient(timeout=_TIMEOUT_S) as client:

                async def enviar(spec: dict) -> tuple[int, str, int]:
                    return await _post(client, spec)

                filas = await _correr(grupos, enviar)
        else:
            filas = await _correr(grupos, poster)
        payload = {
            "revisado_en": datetime.now(timezone.utc).isoformat(),
            "desde_cache": False,
            "avisos": [],
            "agentes": filas,
        }
        if catalogo is None:
            _cache = copy.deepcopy(payload)
            _cache_at = time.monotonic()
        for fila in filas:
            logger.info(
                "[ia-salud] %s estado=%s modelo=%s ms=%s",
                fila["id"],
                fila["estado"],
                fila["modelo"],
                fila["latencia_ms"],
            )
        return payload


def _catalogo() -> list[dict]:
    settings = get_settings()
    base = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    url = f"{base}/chat/completions"
    clave = (settings.openai_api_key or "").strip()
    proveedor = _proveedor(base)
    comun = {
        "servicio": "recu-svp",
        "proveedor": proveedor,
        "clave": "OPENAI_API_KEY",
        "api_key": clave,
        "tipo": "chat",
        "url": url,
        "comprobacion": "Llamada corta al modelo",
        "motivo_sin_clave": "Falta OPENAI_API_KEY en recu-svp.",
    }
    return [
        {
            **comun,
            "id": "svp-economico",
            "nombre": "SVP · modelo económico",
            "uso": "Clasifica actuaciones cuando basta el modelo barato.",
            "modelo": (settings.ai_model_cheap or "").strip(),
        },
        {
            **comun,
            "id": "svp-fuerte",
            "nombre": "SVP · modelo fuerte",
            "uso": "Respaldo del SVP cuando el modelo económico no alcanza.",
            "modelo": (settings.ai_model_strong or "").strip(),
        },
    ]


def _proveedor(base: str) -> str:
    host = urlparse(base).hostname or ""
    if "openrouter" in host:
        return "OpenRouter"
    if not host or "openai" in host:
        return "OpenAI"
    return host


def _agrupar(specs: list[dict]) -> list[list[dict]]:
    grupos: list[list[dict]] = []
    indice: dict[str, int] = {}
    for spec in specs:
        if not spec.get("api_key"):
            firma = f"local:{spec['id']}"
        else:
            digest = hashlib.sha256(str(spec.get("api_key") or "").encode()).hexdigest()[:16]
            firma = "|".join([spec["url"], spec["modelo"], digest])
        if firma not in indice:
            indice[firma] = len(grupos)
            grupos.append([])
        grupos[indice[firma]].append(spec)
    return grupos


async def _correr(grupos: list[list[dict]], poster) -> list[dict]:
    cubetas: list[list[list[dict]]] = []
    indice: dict[str, int] = {}
    for grupo in grupos:
        if grupo[0].get("api_key"):
            firma = hashlib.sha256(str(grupo[0].get("api_key") or "").encode()).hexdigest()[:16]
        else:
            firma = f"local:{grupo[0]['id']}"
        if firma not in indice:
            indice[firma] = len(cubetas)
            cubetas.append([])
        cubetas[indice[firma]].append(grupo)

    async def _cubeta(grupos_clave: list[list[dict]]) -> list[list[dict]]:
        salida: list[list[dict]] = []
        for grupo in grupos_clave:
            salida.append(await _evaluar_grupo(grupo, poster))
        return salida

    bloques = await asyncio.gather(*[_cubeta(cubeta) for cubeta in cubetas])
    por_id = {fila["id"]: fila for bloque in bloques for grupo in bloque for fila in grupo}
    orden = []
    for grupo in grupos:
        for spec in grupo:
            orden.append(por_id[spec["id"]])
    return orden


async def _evaluar_grupo(specs: list[dict], poster) -> list[dict]:
    muestra = specs[0]
    if not muestra.get("api_key"):
        return [_fila(spec, "sin_configurar", muestra.get("motivo_sin_clave") or "Falta la clave.", None) for spec in specs]
    if not str(muestra.get("modelo") or "").strip():
        return [_fila(spec, "sin_configurar", "Falta el nombre del modelo.", None) for spec in specs]
    payload = {
        "model": muestra["modelo"],
        "temperature": 0,
        "max_tokens": 32,
        "messages": [{"role": "user", "content": "Responde únicamente: ok"}],
    }
    try:
        status, cuerpo, latencia = await poster({**muestra, "payload": payload})
    except httpx.TimeoutException:
        return [_fila(spec, "error", "El proveedor no respondió a tiempo.", None) for spec in specs]
    except httpx.HTTPError:
        return [_fila(spec, "error", "No se pudo conectar con el proveedor.", None) for spec in specs]
    except Exception:
        logger.exception("[ia-salud] Error al sondear %s", muestra.get("id"))
        return [_fila(spec, "error", "No se pudo conectar con el proveedor.", None) for spec in specs]
    estado, motivo = _interpretar(status, cuerpo)
    return [_fila(spec, estado, motivo, latencia) for spec in specs]


def _interpretar(status: int, cuerpo: str) -> tuple[str, str]:
    data = _json(cuerpo)
    if isinstance(data, dict) and data.get("error"):
        texto = data["error"].get("message") if isinstance(data["error"], dict) else str(data["error"])
        codigo = status if status >= 400 else 400
        return "error", explicar_fallo_proveedor(codigo, texto or cuerpo)
    if status >= 400 or not isinstance(data, dict):
        if status < 400:
            return "error", "El proveedor no devolvió JSON."
        return "error", explicar_fallo_proveedor(status, cuerpo)
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        return "ok", "La llamada mínima respondió bien."
    return "error", "El modelo respondió sin una completion utilizable."


def _fila(spec: dict, estado: str, motivo: str, latencia: Optional[int]) -> dict:
    return {
        "id": spec["id"],
        "nombre": spec["nombre"],
        "servicio": spec["servicio"],
        "uso": spec["uso"],
        "proveedor": spec["proveedor"],
        "modelo": spec["modelo"],
        "clave": spec["clave"],
        "endpoint": urlparse(str(spec.get("url") or "")).hostname or "",
        "comprobacion": spec.get("comprobacion") or "Llamada corta al modelo",
        "estado": estado,
        "latencia_ms": latencia,
        "motivo": _limpiar(motivo),
    }


async def _post(client: httpx.AsyncClient, spec: dict) -> tuple[int, str, int]:
    headers = {
        "Authorization": f"Bearer {spec['api_key']}",
        "Content-Type": "application/json",
    }
    inicio = time.perf_counter()
    respuesta = await client.post(spec["url"], headers=headers, json=spec["payload"])
    return respuesta.status_code, respuesta.text or "", int((time.perf_counter() - inicio) * 1000)


def _json(cuerpo: str) -> Any:
    try:
        return json.loads(cuerpo or "")
    except (TypeError, ValueError):
        return None


def _mensaje_cuerpo(cuerpo: str) -> str:
    data = _json(cuerpo)
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message") or "")
    return str(cuerpo or "").strip()


def _modelo_no_disponible(texto: str) -> bool:
    if "model" not in texto:
        return False
    return any(pista in texto for pista in ("not found", "does not exist", "no longer", "unavailable", "not a valid"))


def _limpiar(texto: str) -> str:
    return " ".join(_SECRET.sub("[oculto]", str(texto or "")).split())[:500]
