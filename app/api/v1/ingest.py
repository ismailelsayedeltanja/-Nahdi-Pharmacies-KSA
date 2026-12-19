"""Knowledge Base Ingestion & Qdrant Collection Management endpoints."""
## ملفات PDF 

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.rag.chunker import build_chunks_from_document, parse_uploaded_file_to_chunks # تقطيع النصوص
from app.schemas.ingest import CollectionStatsResponse, IngestResponse, IngestTextRequest

router = APIRouter(prefix="/ingest", tags=["Knowledge Base Ingestion"])


@router.post("/text", response_model=IngestResponse, summary="Index raw text into Qdrant")
async def ingest_raw_text(
    payload: IngestTextRequest,
    container: ServiceContainer = Depends(get_container),
) -> IngestResponse:
    """Chunk, embed (dense + sparse), and upsert a text document into Qdrant."""
    chunks = build_chunks_from_document(
        title=payload.title,
        content=payload.content,
        category=payload.category,
        language=payload.language,
        metadata=payload.metadata,
    )
    indexed = await container.qdrant_store.upsert_document_chunks(chunks)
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
    """Parse an uploaded Nahdi catalog or policy document and index it into Qdrant."""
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
    return IngestResponse(
        collection_name=get_settings().qdrant_collection_name,
        documents_processed=1,
        chunks_indexed=indexed,
    )


@router.get("/stats", response_model=CollectionStatsResponse, summary="Inspect Qdrant collection stats")
async def get_qdrant_stats(
    container: ServiceContainer = Depends(get_container),
) -> CollectionStatsResponse:
    """Return total indexed vectors and collection status."""
    return await container.qdrant_store.get_collection_stats()


@router.delete("/collection", summary="Reset Qdrant collection (admin)")
async def reset_qdrant_collection(
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Delete and recreate the Qdrant collection."""
    await container.qdrant_store.delete_collection()
    await container.qdrant_store.ensure_collection_exists()
    return {"status": "recreated", "collection_name": get_settings().qdrant_collection_name}
