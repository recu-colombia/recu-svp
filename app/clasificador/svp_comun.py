"""Adaptadores mínimos que el clasificador espera (take_engine / ollama / markdown)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

_CURRENT_ENGINE: Any = None


def set_catalog_engine(engine: Any) -> None:
    global _CURRENT_ENGINE
    _CURRENT_ENGINE = engine


def clear_catalog_engine() -> None:
    global _CURRENT_ENGINE
    _CURRENT_ENGINE = None


def take_engine(engine: Any = None) -> tuple[Any, bool]:
    if engine is not None:
        return engine, False
    if _CURRENT_ENGINE is None:
        raise RuntimeError("No hay engine SVP configurado para el clasificador")
    return _CURRENT_ENGINE, False


def close_engine(engine: Any, propio: bool) -> None:
    _ = (engine, propio)


def ollama_cfg() -> tuple[str, str]:
    return "", ""


def buscar_md(radicado: str, json_path: Optional[Path] = None) -> Path:
    _ = (radicado, json_path)
    raise FileNotFoundError("buscar_md no aplica en recu-SVP-nuevo")


def texto_doc(doc: Any) -> str:
    return str(getattr(doc, "texto", None) or "")


def ci_sin_conector(texto: str, conector: str) -> str:
    texto = (texto or "").strip()
    conector = (conector or "").strip()
    if texto and conector and texto.upper().startswith(conector.upper()):
        return texto[len(conector) :].strip(" :,-")
    return texto
