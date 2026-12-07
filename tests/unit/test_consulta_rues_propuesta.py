from types import SimpleNamespace

from app.clasificador.consulta_interviniente_rues import (
    elegir_registro_rues,
    mapear_rues_a_interviniente,
    proponer_interviniente_desde_rues,
)


def test_elegir_registro_prefieres_activa():
    regs = [
        {"razon_social": "A", "estado_matricula": "CANCELADA", "fecha_renovacion": "2024-01-01"},
        {"razon_social": "B", "estado_matricula": "ACTIVA", "fecha_renovacion": "2023-01-01"},
    ]
    elegido = elegir_registro_rues(regs)
    assert elegido is not None
    assert elegido["razon_social"] == "B"


def test_mapear_nit_juridica():
    reg = {
        "razon_social": "BANCOLOMBIA S.A.",
        "nit": "8909039381",
        "clase_identificacion": "NIT",
        "organizacion_juridica": "SOCIEDAD ANONIMA",
    }
    campos = mapear_rues_a_interviniente(reg)
    assert campos["tipo_persona"] == "Juridica"
    assert campos["numero_documento"] == "890903938"
    assert "BANCOLOMBIA" in campos["nombre_completo"]


def test_proponer_sin_documento_no_consulta(monkeypatch):
    llamado = {"n": 0}

    def _fake(*_a, **_k):
        llamado["n"] += 1
        return {"success": True, "data": {"registros": [], "total": 0}}

    monkeypatch.setattr(
        "app.clasificador.consulta_interviniente_rues.consultar_rues_por_documento",
        _fake,
    )
    cand = SimpleNamespace(nombre_completo="Acme SAS", numero_documento=None, correo=None)
    out = proponer_interviniente_desde_rues(cand)
    assert llamado["n"] == 0
    assert out["consulta_rues"] is False
    assert out["consulta_rues_omitida_motivo"] == "sin_numero_documento"
    assert out["sugerir_crear_interviniente"] is True
    assert out["fuente_propuesta"] == "extracto_sin_rues"


def test_proponer_con_documento_consulta(monkeypatch):
    def _fake(doc, authorization=None):
        assert doc == "890903938"
        return {
            "success": True,
            "status_code": 200,
            "data": {
                "total": 1,
                "registros": [
                    {
                        "razon_social": "BANCOLOMBIA S.A.",
                        "nit": "890903938",
                        "clase_identificacion": "NIT",
                        "estado_matricula": "ACTIVA",
                        "organizacion_juridica": "SA",
                    }
                ],
                "detalle": {"fuente": "rues_datos_gov_co"},
            },
            "error": None,
        }

    monkeypatch.setattr(
        "app.clasificador.consulta_interviniente_rues.consultar_rues_por_documento",
        _fake,
    )
    cand = SimpleNamespace(nombre_completo="Bancolombia", numero_documento="890903938", correo=None)
    out = proponer_interviniente_desde_rues(cand)
    assert out["consulta_rues"] is True
    assert out["rues_success"] is True
    assert out["sugerir_crear_interviniente"] is True
    assert out["fuente_propuesta"] == "rues_documento"
    assert out["crear_interviniente_ejecutado"] is False
    assert out["interviniente_propuesto"]["nombre_completo"]
