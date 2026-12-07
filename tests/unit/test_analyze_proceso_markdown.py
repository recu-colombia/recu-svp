import pytest
from pydantic import ValidationError

from app.interfaces.http.v2.schemas import AnalyzeProcesoV2Request


def test_analyze_proceso_exige_markdown():
    with pytest.raises(ValidationError):
        AnalyzeProcesoV2Request(proceso_id=1)


def test_analyze_proceso_acepta_markdown_y_partes():
    req = AnalyzeProcesoV2Request(
        proceso_id=10,
        markdown="## Documento: `x.pdf`\n",
        partes_proceso={"acreedor": {"id": 1, "nombre": "ACME"}},
    )
    assert req.proceso_id == 10
    assert "Documento" in req.markdown
    assert req.partes_proceso["acreedor"]["id"] == 1
