"""Knowledge Base Ingestion & Qdrant Collection Management with Redis Static Caching."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.rag.chunker import build_chunks_from_document, parse_uploaded_file_to_chunks
from app.schemas.ingest import CollectionStatsResponse, IngestResponse, IngestTextRequest

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])

STATS_CACHE_KEY = "qdrant_collection_stats"
STATIC_CATEGORIES_CACHE_KEY = "nahdi_kb_categories"
STATIC_CATEGORIES = [
    "general",
    "branches",
    "otc",
    "skincare",
    "baby_care",
    "nuhdeek",
    "delivery",
    "wasfaty",
    "policy",
]


@router.get("/categories", summary="Return cached static Nahdi knowledge categories")
async def get_cached_categories(
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Serve static categories from Redis cache (1h TTL) without hitting databases."""
    cached = await container.redis_client.get_json_cache(STATIC_CATEGORIES_CACHE_KEY)
    if cached:
        return {"categories": cached, "cache_hit": True}
    await container.redis_client.set_json_cache(
        STATIC_CATEGORIES_CACHE_KEY, STATIC_CATEGORIES, ttl_seconds=3600
    )
    return {"categories": STATIC_CATEGORIES, "cache_hit": False}


@router.post("/text", response_model=IngestResponse, summary="Index raw text into Qdrant")
async def ingest_raw_text(
    payload: IngestTextRequest,
    container: ServiceContainer = Depends(get_container),
) -> IngestResponse:
    chunks = build_chunks_from_document(
        title=payload.title,
        content=payload.content,
        category=payload.category,
        language=payload.language,
        metadata=payload.metadata,
    )
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)
    await container.redis_client.invalidate_cache_key(STATS_CACHE_KEY)
    return IngestResponse(
        collection_name=get_settings().qdrant_collection_name,
        documents_processed=1,
        chunks_indexed=indexed,
    )


@router.post("/file", response_model=IngestResponse, summary="Upload PDF/DOCX/JSON/CSV/MD/TXT to Qdrant")
async def ingest_uploaded_file(
    file: UploadFile = File(...),
    category: str = Form(default="general"),
    language: str = Form(default="ar"),
    container: ServiceContainer = Depends(get_container),
) -> IngestResponse:
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    chunks = parse_uploaded_file_to_chunks(
        filename=file.filename or "uploaded_doc.txt",
        raw_bytes=raw_bytes,
        category=category,
        language=language,
    )
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)
    await container.redis_client.invalidate_cache_key(STATS_CACHE_KEY)
    return IngestResponse(
        collection_name=get_settings().qdrant_collection_name,
        documents_processed=1,
        chunks_indexed=indexed,
    )


@router.get("/stats", response_model=CollectionStatsResponse, summary="Inspect cached Qdrant stats")
async def get_qdrant_stats(
    container: ServiceContainer = Depends(get_container),
) -> CollectionStatsResponse:
    """Return Qdrant stats cached in Redis (60s TTL) to avoid hammering Qdrant on dashboard loads."""
    cached = await container.redis_client.get_json_cache(STATS_CACHE_KEY)
    if isinstance(cached, dict):
        return CollectionStatsResponse(**cached)

    stats = await container.qdrant_store.get_collection_stats()
    await container.redis_client.set_json_cache(
        STATS_CACHE_KEY,
        stats.model_dump(),
        ttl_seconds=get_settings().static_cache_ttl_seconds,
    )
    return stats


@router.delete("/collection", summary="Reset Qdrant collection (admin)")
async def reset_qdrant_collection(
    container: ServiceContainer = Depends(get_container),
) -> dict:
    await container.qdrant_store.delete_collection()
    await container.qdrant_store.ensure_collection_exists()
    await container.redis_client.invalidate_cache_key(STATS_CACHE_KEY)
    return {"status": "recreated", "collection_name": get_settings().qdrant_collection_name}
