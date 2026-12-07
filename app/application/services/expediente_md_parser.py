"""Parte el markdown del expediente (contrato ## Documento / ### Página N de M)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_DOC_RE = re.compile(r"^## Documento: `(.+)`\s*$", re.MULTILINE)
_RUTA_RE = re.compile(r"^- \*\*Ruta relativa:\*\* `(.+)`\s*$", re.MULTILINE)
_PAGINA_RE = re.compile(r"^### Página (\d+) de (\d+)\s*$", re.MULTILINE)


@dataclass
class Pagina:
    numero: int
    total: int
    texto: str


@dataclass
class DocumentoExpediente:
    nombre: str
    ruta_relativa: str
    paginas: list[Pagina] = field(default_factory=list)

    @property
    def texto(self) -> str:
        return "\n\n".join(p.texto for p in self.paginas if p.texto)


def parsear_expediente_md(texto: str) -> list[DocumentoExpediente]:
    marcas = list(_DOC_RE.finditer(texto or ""))
    documentos: list[DocumentoExpediente] = []
    for i, marca in enumerate(marcas):
        inicio = marca.end()
        fin = marcas[i + 1].start() if i + 1 < len(marcas) else len(texto)
        bloque = texto[inicio:fin]
        ruta_match = _RUTA_RE.search(bloque)
        ruta = ruta_match.group(1) if ruta_match else marca.group(1)
        doc = DocumentoExpediente(nombre=marca.group(1), ruta_relativa=ruta)
        paginas = list(_PAGINA_RE.finditer(bloque))
        for j, pag in enumerate(paginas):
            p_ini = pag.end()
            p_fin = paginas[j + 1].start() if j + 1 < len(paginas) else len(bloque)
            cuerpo = bloque[p_ini:p_fin].strip("\n")
            doc.paginas.append(
                Pagina(
                    numero=int(pag.group(1)),
                    total=int(pag.group(2)),
                    texto=cuerpo,
                )
            )
        documentos.append(doc)
    return documentos
