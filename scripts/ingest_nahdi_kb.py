"""CLI script to seed Qdrant with the Nahdi Pharmacies KSA knowledge base."""

import asyncio
import json
from pathlib import Path

from app.core.logging import configure_structured_logging, get_logger
from app.rag.chunker import build_chunks_from_document
from app.rag.embeddings import HybridEmbeddingService
from app.rag.qdrant_store import QdrantHybridStore

logger = get_logger(__name__)


async def seed_nahdi_knowledge_base(kb_path: Path) -> None:
    """Load JSON knowledge base, chunk documents, and upsert dense+sparse vectors into Qdrant."""
    configure_structured_logging("INFO")
    raw_docs = json.loads(await asyncio.to_thread(kb_path.read_text, encoding="utf-8"))

    embedding_service = HybridEmbeddingService()
    store = QdrantHybridStore(embedding_service=embedding_service)
    await store.ensure_collection_exists()

    all_chunks = []
    for doc in raw_docs:
        all_chunks.extend(
            build_chunks_from_document(
                title=doc["title"],
                content=doc["content"],
                category=doc.get("category", "general"),
                language=doc.get("language", "bilingual"),
                metadata=doc.get("metadata", {}),
            )
        )

    indexed_count = await store.upsert_document_chunks(all_chunks)
    stats = await store.get_collection_stats()
    logger.info(
        "nahdi_kb_seeded_successfully",
        documents=len(raw_docs),
        chunks_indexed=indexed_count,
        total_points=stats.points_count,
    )
    await store.close()


if __name__ == "__main__":
    default_kb = Path(__file__).resolve().parents[1] / "data" / "nahdi_knowledge_base.json"
    asyncio.run(seed_nahdi_knowledge_base(default_kb))
