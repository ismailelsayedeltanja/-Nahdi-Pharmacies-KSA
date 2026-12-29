"""Production ARQ background worker for heavy document ingestion jobs."""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from arq.jobs import Job, JobStatus

from app.api.dependencies import ServiceContainer, build_service_container
from app.core.config import get_settings
from app.core.logging import configure_structured_logging, get_logger
from app.rag.chunker import parse_uploaded_file_to_chunks

logger = get_logger(__name__)

_PARSE_TIMEOUT_SECONDS = 120.0
_UPSERT_TIMEOUT_SECONDS = 300.0


def get_arq_redis_settings() -> RedisSettings:
    """Build ARQ RedisSettings directly from the validated REDIS_URL."""
    return RedisSettings.from_dsn(get_settings().redis_url)


async def startup(ctx: dict[str, Any]) -> None:
    """Initialize shared RAG services once when the ARQ worker boots."""
    configure_structured_logging()
    container = build_service_container()
    ctx["container"] = container
    logger.info("arq_worker_started", collection=get_settings().qdrant_collection_name)


async def shutdown(ctx: dict[str, Any]) -> None:
    """Gracefully release worker resources on SIGTERM."""
    container: ServiceContainer | None = ctx.get("container")
    if container is not None:
        close_fn = getattr(container, "close", None)
        if callable(close_fn):
            maybe_coro = close_fn()
            if inspect.isawaitable(maybe_coro):
                await maybe_coro
    logger.info("arq_worker_stopped")


async def ingest_file_job(
    ctx: dict[str, Any],
    *,
    filename: str,
    raw_bytes: bytes,
    category: str = "general",
    language: str = "ar",
) -> dict[str, Any]:
    """Parse an uploaded document and upsert its hybrid vectors into Qdrant."""
    started_at = time.perf_counter()
    container: ServiceContainer = ctx["container"]
    chunks = await asyncio.wait_for(
        asyncio.to_thread(
            parse_uploaded_file_to_chunks,
            filename=filename,
            raw_bytes=raw_bytes,
            category=category,
            language=language,
        ),
        timeout=_PARSE_TIMEOUT_SECONDS,
    )
    if not chunks:
        raise ValueError(
            f"No text extracted from '{filename}'. If scanned PDF, OCR is required."
        )

    indexed = await asyncio.wait_for(
        container.qdrant_store.upsert_document_chunks(chunks),
        timeout=_UPSERT_TIMEOUT_SECONDS,
    )
    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
    collection_name = get_settings().qdrant_collection_name
    logger.info(
        "arq_ingest_job_completed",
        filename=filename,
        chunks_indexed=indexed,
        elapsed_ms=elapsed_ms,
    )
    return {
        "status": "indexed",
        "collection_name": collection_name,
        "documents_processed": 1,
        "chunks_indexed": int(indexed),
        "elapsed_ms": elapsed_ms,
    }


async def enqueue_ingest_file_job(
    *,
    filename: str,
    raw_bytes: bytes,
    category: str,
    language: str,
) -> str:
    """Push a heavy file-ingestion task onto the Redis ARQ queue and return job_id."""
    pool: ArqRedis = await create_pool(get_arq_redis_settings())
    try:
        job = await pool.enqueue_job(
            "ingest_file_job",
            filename=filename,
            raw_bytes=raw_bytes,
            category=category,
            language=language,
        )
        if job is None:
            raise RuntimeError("ARQ returned no job handle (duplicate or rejected job).")
        return str(job.job_id)
    finally:
        await pool.aclose()


async def get_ingest_job_status(job_id: str) -> dict[str, Any]:
    """Fetch the current status and result/error of an ARQ ingestion job."""
    pool: ArqRedis = await create_pool(get_arq_redis_settings())
    try:
        job = Job(job_id, redis=pool)
        job_status = await job.status()
        status_str = str(job_status.value)
        if job_status == JobStatus.complete:
            info = await job.result_info()
            if info is not None and not info.success:
                return {
                    "job_id": job_id,
                    "status": "failed",
                    "result": None,
                    "error": str(info.result),
                }
            result_payload: Any = info.result if info is not None else None
            return {
                "job_id": job_id,
                "status": "complete",
                "result": result_payload if isinstance(result_payload, dict) else None,
                "error": None,
            }
        return {
            "job_id": job_id,
            "status": status_str,
            "result": None,
            "error": None,
        }
    finally:
        await pool.aclose()


class WorkerSettings:
    """ARQ worker entrypoint: `arq app.workers.arq_worker.WorkerSettings`."""

    functions = [ingest_file_job]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = get_arq_redis_settings()
    max_jobs = 4
    job_timeout = 600
    keep_result = 3600
