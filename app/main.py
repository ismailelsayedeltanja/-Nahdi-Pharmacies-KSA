## FastAPI Application Factory with Lifespan, Structured Logging, CORS, and Prometheus Metrics.
## uvicorn app.main:app
from contextlib import asynccontextmanager # old >> on_event 
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.dependencies import build_service_container
from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_structured_logging, get_logger
from app.db.session import close_database_engine, initialize_database_tables

logger = get_logger(__name__)

@asynccontextmanager # on_event("startup") # on_event("shutdown")
async def app_lifespan(app: FastAPI):
    ## Initialize DB tables Qdrant hybrid collection and singleton services on startup
    settings = get_settings()
    configure_structured_logging(settings.log_level)

    container = build_service_container() 
    app.state.container = container

    try: ##حتى لا ينهار السيرفر لو كانت إحدى قواعد البيانات ما زالت تقل
        await initialize_database_tables()
        await container.qdrant_store.ensure_collection_exists()
        logger.info(
            "nahdi_rag_service_started",
            env=settings.app_env,
            whatsapp_number=settings.whatsapp_business_number,
            qdrant_collection=settings.qdrant_collection_name,
        )
    except Exception as exc:
        logger.warning("startup_dependency_bootstrap_deferred", error=str(exc))

    yield ## Graceful Shutdown bamel close lkol el containers
    await container.groq_client.close()
    await container.qdrant_store.close()
    await container.redis_client.close()
    await close_database_engine()
    logger.info("nahdi_rag_service_stopped")


def create_application() -> FastAPI:
    #Construct and configure the production FastAPI instance
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description=(
            "Production-grade Advanced RAG Platform for Nahdi Pharmacies (KSA) featuring "
            "Hybrid Qdrant Search (Dense + BM25 RRF), Cross-Encoder Reranking, Groq LLM, "
            "Saudi/Egyptian/English Dialect Adaptation, Tiered Redis+PostgreSQL Memory, "
            "and WhatsApp Business integration (01024438012)."
        ),
        lifespan=app_lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http") ## يولد X-Request-ID 
    async def attach_request_correlation_id(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID", str(uuid4()))
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id, path=request.url.path)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response

    register_exception_handlers(app)
    app.include_router(api_v1_router, prefix=settings.api_v1_prefix)

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_application()
