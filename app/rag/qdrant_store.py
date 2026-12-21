"""Async Qdrant Vector Store with Hybrid Dense+Sparse Search and Reciprocal Rank Fusion (RRF)."""

from typing import Any

from qdrant_client import AsyncQdrantClient, models

from app.core.config import get_settings
from app.core.exceptions import VectorStoreError
from app.core.logging import get_logger
from app.rag.chunker import DocumentChunk
from app.rag.embeddings import HybridEmbeddingService
from app.schemas.chat import SourceCitation
from app.schemas.ingest import CollectionStatsResponse

logger = get_logger(__name__)

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"


class QdrantHybridStore:
    """Manages Qdrant collections with named dense + sparse vectors and server-side RRF fusion."""

    def __init__(self, embedding_service: HybridEmbeddingService) -> None:
        self._settings = get_settings()
        self._embeddings = embedding_service
        self._client = AsyncQdrantClient(
            url=self._settings.qdrant_url,
            api_key=self._settings.qdrant_api_key or None,
            timeout=int(15.0),
        )
        self._collection = self._settings.qdrant_collection_name

    async def ensure_collection_exists(self) -> None:
        """Idempotently create the hybrid dense+sparse Qdrant collection and payload indexes."""
        try:
            exists = await self._client.collection_exists(self._collection)
            if not exists:
                logger.info("creating_qdrant_hybrid_collection", collection=self._collection)
                await self._client.create_collection(
                    collection_name=self._collection,
                    vectors_config={
                        DENSE_VECTOR_NAME: models.VectorParams(
                            size=self._settings.embedding_dimension,
                            distance=models.Distance.COSINE,
                        )
                    },
                    sparse_vectors_config={
                        SPARSE_VECTOR_NAME: models.SparseVectorParams(
                            modifier=models.Modifier.IDF,
                        )
                    },
                )
                for field_name in ("category", "language"):
                    await self._client.create_payload_index(
                        collection_name=self._collection,
                        field_name=field_name,
                        field_schema=models.PayloadSchemaType.KEYWORD,
                    )
        except Exception as exc:
            logger.error("qdrant_collection_init_failed", error=str(exc))
            raise VectorStoreError(f"Failed to initialize Qdrant collection: {exc}") from exc

    async def upsert_document_chunks(self, chunks: list[DocumentChunk]) -> int:
        """Embed and upsert document chunks into Qdrant in batches."""
        if not chunks:
            return 0
        await self.ensure_collection_exists()

        texts = [c.content for c in chunks]
        dense_vecs, sparse_vecs = self._embeddings.embed_documents(texts)

        points: list[models.PointStruct] = []
        for chunk, d_vec, s_vec in zip(chunks, dense_vecs, sparse_vecs, strict=True):
            points.append(
                models.PointStruct(
                    id=chunk.chunk_id,
                    vector={
                        DENSE_VECTOR_NAME: d_vec,
                        SPARSE_VECTOR_NAME: models.SparseVector(
                            indices=s_vec["indices"],
                            values=s_vec["values"],
                        ),
                    },
                    payload={
                        "title": chunk.title,
                        "content": chunk.content,
                        "category": chunk.category,
                        "language": chunk.language,
                        "metadata": chunk.metadata,
                    },
                )
            )

        batch_size = 64
        for i in range(0, len(points), batch_size):
            await self._client.upsert(
                collection_name=self._collection,
                points=points[i : i + batch_size],
                wait=True,
            )

        logger.info("qdrant_chunks_upserted", count=len(points), collection=self._collection)
        return len(points)

    async def hybrid_retrieve_documents(
        self,
        queries: list[str],
        *,
        top_k: int | None = None,
        category_filter: str | None = None,
    ) -> list[SourceCitation]:
        """Run Hybrid Dense + Sparse RRF search across one or more expanded queries and deduplicate."""
        limit = top_k or self._settings.rag_top_k_retrieval
        query_filter = self._build_metadata_filter(category_filter)

        merged_results: dict[str, SourceCitation] = {}

        for q in queries:
            dense_vec, sparse_vec = self._embeddings.embed_query(q)
            try:
                if self._settings.rag_enable_hybrid_search and sparse_vec["indices"]:
                    response = await self._client.query_points(
                        collection_name=self._collection,
                        prefetch=[
                            models.Prefetch(
                                query=dense_vec,
                                using=DENSE_VECTOR_NAME,
                                limit=limit * 2,
                                filter=query_filter,
                            ),
                            models.Prefetch(
                                query=models.SparseVector(
                                    indices=sparse_vec["indices"],
                                    values=sparse_vec["values"],
                                ),
                                using=SPARSE_VECTOR_NAME,
                                limit=limit * 2,
                                filter=query_filter,
                            ),
                        ],
                        query=models.FusionQuery(fusion=models.Fusion.RRF),
                        limit=limit,
                        with_payload=True,
                    )
                else:
                    response = await self._client.query_points(
                        collection_name=self._collection,
                        query=dense_vec,
                        using=DENSE_VECTOR_NAME,
                        query_filter=query_filter,
                        limit=limit,
                        with_payload=True,
                    )
            except Exception as exc:
                logger.error("qdrant_hybrid_search_failed", query=q, error=str(exc))
                raise VectorStoreError(f"Qdrant retrieval failed: {exc}") from exc

            for point in response.points:
                payload: dict[str, Any] = point.payload or {}
                cid = str(point.id)
                score = float(point.score or 0.0)
                if cid not in merged_results or score > merged_results[cid].score:
                    merged_results[cid] = SourceCitation(
                        chunk_id=cid,
                        title=str(payload.get("title", "Nahdi Knowledge Base")),
                        category=str(payload.get("category", "general")),
                        score=round(score, 4),
                        excerpt=str(payload.get("content", "")),
                        metadata=dict(payload.get("metadata") or {}),
                    )

        sorted_hits = sorted(merged_results.values(), key=lambda x: x.score, reverse=True)
        return sorted_hits[:limit]

    async def get_collection_stats(self) -> CollectionStatsResponse:
        """Return live point count and collection status from Qdrant."""
        try:
            exists = await self._client.collection_exists(self._collection)
            if not exists:
                return CollectionStatsResponse(
                    collection_name=self._collection,
                    points_count=0,
                    vectors_count=0,
                    status="not_created",
                )
            info = await self._client.get_collection(self._collection)
            points = int(info.points_count or 0)
            return CollectionStatsResponse(
                collection_name=self._collection,
                points_count=points,
                vectors_count=points,
                status=str(info.status.value if hasattr(info.status, "value") else info.status),
            )
        except Exception as exc:
            raise VectorStoreError(f"Failed to get Qdrant stats: {exc}") from exc

    async def delete_collection(self) -> None:
        """Drop the Qdrant collection (admin reset)."""
        await self._client.delete_collection(self._collection)

    async def check_health(self) -> bool:
        """Check Qdrant readiness."""
        try:
            await self._client.get_collections()
            return True
        except Exception:
            return False

    async def close(self) -> None:
        await self._client.close()

    @staticmethod
    def _build_metadata_filter(category_filter: str | None) -> models.Filter | None:
        if not category_filter:
            return None
        return models.Filter(
            must=[
                models.FieldCondition(
                    key="category",
                    match=models.MatchValue(value=category_filter),
                )
            ]
        )
