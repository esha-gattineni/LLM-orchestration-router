from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.config import settings
from app.services.llm_client import get_llm_client

router = APIRouter()


@router.get("/", summary="Liveness probe")
async def liveness():
    return {"status": "ok", "version": settings.APP_VERSION}


@router.get("/ready", summary="Readiness probe")
async def readiness():
    models = sorted(m.value for m in get_llm_client().available_models())
    status = 200 if models else 503
    return JSONResponse(
        {"status": "ready" if models else "no_provider_configured", "models": models},
        status_code=status,
    )
