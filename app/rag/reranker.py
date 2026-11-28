"""Cross-Encoder / BGE Reranker with lightweight lexical overlap fallback."""

import re

from app.core.config import get_settings
from app.core.logging import get_logger
from app.schemas.chat import SourceCitation

logger = get_logger(__name__)


class DocumentReranker:
    """Reranks candidate chunks returned by Qdrant hybrid search to maximize precision@K."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._model = None
        self._attempted_load = False

    def _lazy_load_reranker(self) -> None:
        if self._attempted_load or not self._settings.reranker_enabled:
            return
        self._attempted_load = True
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            logger.info("loading_cross_encoder_reranker", model=self._settings.reranker_model_name)
            self._model = TextCrossEncoder(model_name=self._settings.reranker_model_name)
        except Exception as exc:
            logger.warning("cross_encoder_unavailable_using_lexical_rerank", error=str(exc))

    def rerank_candidate_chunks(
        self,
        query: str,
        candidates: list[SourceCitation],
        *,
        top_k: int | None = None,
    ) -> list[SourceCitation]:
        """Score and re-order retrieved chunks using a Cross-Encoder or lexical boost."""
        limit = top_k or self._settings.rag_top_k_rerank
        if not candidates:
            return []
        if not self._settings.reranker_enabled:
            return candidates[:limit]

        self._lazy_load_reranker()
        if self._model is not None:
            try:
                passages = [c.excerpt for c in candidates]
                scores = list(self._model.rerank(query, passages))
                reranked: list[SourceCitation] = []
                for chunk, score in zip(candidates, scores, strict=True):
                    reranked.append(chunk.model_copy(update={"score": round(float(score), 4)}))
                reranked.sort(key=lambda item: item.score, reverse=True)
                return reranked[:limit]
            except Exception as exc:
                logger.warning("cross_encoder_scoring_failed_fallback", error=str(exc))

        # Graceful lexical overlap + RRF score blend fallback
        query_tokens = set(re.findall(r"[\u0600-\u06FFa-zA-Z0-9]+", query.lower()))
        scored: list[SourceCitation] = []
        for chunk in candidates:
            doc_tokens = set(re.findall(r"[\u0600-\u06FFa-zA-Z0-9]+", chunk.excerpt.lower()))
            overlap = (len(query_tokens & doc_tokens) / max(1, len(query_tokens))) if query_tokens else 0.0
            blended_score = round(0.7 * chunk.score + 0.3 * overlap, 4)
            scored.append(chunk.model_copy(update={"score": blended_score}))

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:limit]
