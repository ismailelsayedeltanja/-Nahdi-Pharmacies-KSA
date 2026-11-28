"""Liveness and Readiness health-check endpoints for Docker/Kubernetes probes."""

from fastapi import APIRouter, Depends, Response, status

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.db.session import check_database_health

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("/live", summary="Liveness probe")
async def liveness_probe() -> dict:
    """Return 200 if the FastAPI event loop is alive."""
    settings = get_settings()
    return {
        "status": "alive",
        "service": settings.app_name,
        "whatsapp_business_number": settings.whatsapp_business_number,
    }


@router.get("/ready", summary="Readiness probe across Qdrant, PostgreSQL, and Redis")
async def readiness_probe(
    response: Response,
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Verify connectivity to Qdrant, PostgreSQL, and Redis."""
    qdrant_ok = await container.qdrant_store.check_health()
    postgres_ok = await check_database_health()
    redis_ok = await container.redis_client.ping()

    all_ready = qdrant_ok and postgres_ok and redis_ok
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if all_ready else "degraded",
        "dependencies": {
            "qdrant": "ok" if qdrant_ok else "unreachable",
            "postgres": "ok" if postgres_ok else "unreachable",
            "redis": "ok" if redis_ok else "unreachable",
        },
    }
