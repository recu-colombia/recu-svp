import logging

from fastapi import FastAPI, HTTPException, Request

from app.config import get_settings
from app.infrastructure.ai.salud import sondear_svp
from app.interfaces.http.v2.routes import router as analyze_v2_router

settings = get_settings()
logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

app = FastAPI(title=settings.app_name)
app.include_router(analyze_v2_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ia/salud")
async def ia_salud(request: Request, forzar: bool = False) -> dict:
    """Sonda mínima de los modelos del SVP. El acceso de la pantalla lo controla el gateway."""
    autorizacion = request.headers.get("authorization") or ""
    if not autorizacion.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Token de autenticación requerido")
    return await sondear_svp(forzar=forzar)
