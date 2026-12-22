"""Multilingual Dense & Sparse Embedding Generator (FastEmbed + BM25 for Arabic/English)."""
from typing import Any
## التخزين في Qdrant

import hashlib
import math
import re
from collections import Counter

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class HybridEmbeddingService:
    """Produces both dense semantic vectors and sparse lexical vectors for Qdrant hybrid search.

    Uses FastEmbed (`intfloat/multilingual-e5-large` + `Qdrant/bm25`) in production,
    with a deterministic lightweight fallback if running in restricted offline test environments.
    """

    def __init__(self) -> None:
        self._settings = get_settings()
        self._dense_model: Any = None
        self._sparse_model: Any = None
        self._initialized = False

    def _lazy_load_models(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        if self._settings.embedding_provider == "hash_fallback":
            return
        try:
            from fastembed import SparseTextEmbedding, TextEmbedding

            logger.info(
                "loading_embedding_models",
                dense=self._settings.embedding_model_name,
                sparse=self._settings.sparse_embedding_model,
            )
            self._dense_model = TextEmbedding(model_name=self._settings.embedding_model_name)
            self._sparse_model = SparseTextEmbedding(model_name=self._settings.sparse_embedding_model)
        except Exception as exc:
            logger.warning("fastembed_unavailable_using_fallback", error=str(exc))

    def embed_documents(self, texts: list[str]) -> tuple[list[list[float]], list[dict[str, list]]]:
        """Generate dense and sparse embeddings for document passages."""
        self._lazy_load_models()
        # E5 models expect "passage: " prefix for indexed chunks
        prefixed = [
            f"passage: {t}" if "e5" in self._settings.embedding_model_name.lower() else t
            for t in texts
        ]
        if self._dense_model is not None and self._sparse_model is not None:
            dense_vecs = [vec.tolist() for vec in self._dense_model.embed(prefixed)]
            sparse_vecs = [
                {"indices": sv.indices.tolist(), "values": sv.values.tolist()}
                for sv in self._sparse_model.embed(texts)
            ]
            return dense_vecs, sparse_vecs

        return (
            [self._deterministic_dense_vector(t) for t in texts],
            [self._deterministic_sparse_vector(t) for t in texts],
        )

    def embed_query(self, query: str) -> tuple[list[float], dict[str, list]]:
        """Generate dense and sparse embeddings for a user query."""
        self._lazy_load_models()
        prefixed = (
            f"query: {query}" if "e5" in self._settings.embedding_model_name.lower() else query
        )
        if self._dense_model is not None and self._sparse_model is not None:
            dense_vec = next(iter(self._dense_model.embed([prefixed]))).tolist()
            sv = next(iter(self._sparse_model.embed([query])))
            sparse_vec = {"indices": sv.indices.tolist(), "values": sv.values.tolist()}
            return dense_vec, sparse_vec

        return self._deterministic_dense_vector(query), self._deterministic_sparse_vector(query)

    def _deterministic_dense_vector(self, text: str) -> list[float]:
        """Deterministic normalized hash vector used only as an offline test fallback."""
        dim = self._settings.embedding_dimension
        tokens = re.findall(r"[\u0600-\u06FFa-zA-Z0-9]+", text.lower())
        vec = [0.0] * dim
        for tok in tokens:
            h = int(hashlib.md5(tok.encode("utf-8")).hexdigest(), 16)
            vec[h % dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    @staticmethod
    def _deterministic_sparse_vector(text: str) -> dict[str, list]:
        """Deterministic BM25-like sparse bag-of-words vector fallback."""
        tokens = re.findall(r"[\u0600-\u06FFa-zA-Z0-9]+", text.lower())
        counts = Counter(tokens)
        indices: list[int] = []
        values: list[float] = []
        for tok, freq in counts.items():
            idx = int(hashlib.md5(tok.encode("utf-8")).hexdigest()[:8], 16) % 100000
            indices.append(idx)
            values.append(float(1.0 + math.log(freq)))
        return {"indices": indices, "values": values}
