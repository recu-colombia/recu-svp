"""Sonda del SVP sin salir a la red."""

import pytest

from app.infrastructure.ai.salud import explicar_fallo_proveedor, limpiar_cache, sondear_svp


@pytest.fixture(autouse=True)
def _cache_limpio():
    limpiar_cache()
    yield
    limpiar_cache()


def _spec(agente_id: str, modelo: str) -> dict:
    return {
        "id": agente_id,
        "nombre": agente_id,
        "servicio": "recu-svp",
        "uso": "Clasifica actuaciones.",
        "proveedor": "OpenRouter",
        "modelo": modelo,
        "clave": "OPENAI_API_KEY",
        "api_key": "sk-svp-clavesecretadeprueba",
        "tipo": "chat",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "comprobacion": "Llamada corta al modelo",
        "motivo_sin_clave": "Falta OPENAI_API_KEY en recu-svp.",
    }


def test_explica_cupo_agotado():
    texto = explicar_fallo_proveedor(402, '{"error":{"message":"insufficient credits"}}')
    assert "crédito" in texto.lower()


@pytest.mark.asyncio
async def test_modelos_distintos_se_prueban_por_separado_y_no_filtra_la_clave():
    vistos = []

    async def poster(spec):
        vistos.append(spec["modelo"])
        if spec["modelo"] == "modelo-fuerte":
            return 404, '{"error":{"message":"model not found sk-svp-clavesecretadeprueba"}}', 11
        return 200, '{"choices":[{"message":{"content":"ok"}}]}', 6

    data = await sondear_svp(
        forzar=True,
        catalogo=[_spec("svp-economico", "modelo-barato"), _spec("svp-fuerte", "modelo-fuerte")],
        poster=poster,
    )
    assert vistos == ["modelo-barato", "modelo-fuerte"]
    por_id = {fila["id"]: fila for fila in data["agentes"]}
    assert por_id["svp-economico"]["estado"] == "ok"
    assert por_id["svp-fuerte"]["estado"] == "error"
    assert "clavesecretadeprueba" not in por_id["svp-fuerte"]["motivo"]
    assert "api_key" not in por_id["svp-fuerte"]
