"""Enterprise-Grade Multilingual Document Reranker for Production RAG.

Production engineering patterns implemented:
1. Thread-Safe Double-Checked Lazy Loading: Uses a threading.Lock so concurrent requests
   never trigger duplicate multi-GB Cross-Encoder model loads.
2. Sigmoid Score Calibration: Normalizes raw Cross-Encoder logits (-inf, +inf) into
   calibrated [0.0, 1.0] probabilities for consistent threshold filtering and observability.
3. Near-Duplicate Diversity Filtering (Jaccard Deduplication): Removes overlapping or
   redundant chunks before filling Top-K so the LLM receives maximum unique evidence.
4. Arabic/English-Aware Lexical + Title Boost Fallback: Normalizes Arabic orthography
   (Alef/Teh/Ya/diacritics), strips Arabic/English stopwords, boosts title and exact-term
   matches, and blends smoothly with Qdrant RRF scores (<1ms CPU latency even when the
   heavy Cross-Encoder is disabled).
5. Structured Telemetry: Logs mode, input/output counts, duplicates dropped, and latency_ms.
"""

from __future__ import annotations
from typing import Any

import math
import re
import threading
import time

from app.core.config import get_settings
from app.core.logging import get_logger
from app.schemas.chat import SourceCitation

logger = get_logger(__name__)

TOKEN_PATTERN = re.compile(r"[\u0600-\u06FFa-zA-Z0-9]+")
ARABIC_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670]")

STOPWORDS: frozenset[str] = frozenset(
    {
        # Arabic common stopwords
        "في", "من", "على", "الى", "عن", "مع", "هل", "ما", "هو", "هي", "هذا", "هذه",
        "ذلك", "تلك", "التي", "الذي", "ان", "او", "و", "ثم", "كان", "تكون", "لا", "لم",
        "لن", "قد", "كل", "بعد", "قبل", "بين", "عند", "حتى", "اذا", "لو", "يا",
        # English common stopwords
        "the", "is", "are", "was", "were", "a", "an", "of", "to", "in", "on", "for",
        "with", "and", "or", "at", "by", "from", "as", "it", "this", "that", "be", "do",
    }
)


def _normalize_for_lexical(text: str) -> str:
    """Normalize Arabic/English text for accurate cross-dialect lexical matching."""
    text = ARABIC_DIACRITICS.sub("", text)
    text = re.sub(r"[إأآا]", "ا", text)
    text = text.replace("ى", "ي").replace("ة", "ه")
    return text.lower()


def _tokenize(text: str) -> set[str]:
    """Extract normalized, stopword-filtered content tokens."""
    norm = _normalize_for_lexical(text)
    return {tok for tok in TOKEN_PATTERN.findall(norm) if len(tok) > 1 and tok not in STOPWORDS}


def _sigmoid(logit: float) -> float:
    """Numerically stable sigmoid mapping raw Cross-Encoder logits into [0.0, 1.0]."""
    if logit >= 0:
        z = math.exp(-min(logit, 60.0))
        return 1.0 / (1.0 + z)
    z = math.exp(max(logit, -60.0))
    return z / (1.0 + z)


def _jaccard_similarity(tokens_a: set[str], tokens_b: set[str]) -> float:
    if not tokens_a or not tokens_b:
        return 0.0
    union = len(tokens_a | tokens_b)
    return len(tokens_a & tokens_b) / union if union else 0.0


class DocumentReranker:
    """Reranks and deduplicates Qdrant hybrid candidates to maximize Precision@K."""

    def __init__(self, *, dedup_similarity_threshold: float = 0.80) -> None:
        self._settings = get_settings()
        self._model: Any = None
        self._attempted_load = False
        self._load_lock = threading.Lock()
        self._dedup_threshold = dedup_similarity_threshold

    def _lazy_load_reranker(self) -> None:
        """Thread-safe double-checked lazy loader for the Cross-Encoder model."""
        if self._attempted_load or not self._settings.reranker_enabled:
            return
        with self._load_lock:
            if self._attempted_load:
                return
            self._attempted_load = True
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder

                logger.info(
                    "loading_cross_encoder_reranker",
                    model=self._settings.reranker_model_name,
                )
                self._model = TextCrossEncoder(model_name=self._settings.reranker_model_name)
            except Exception as exc:
                logger.warning("cross_encoder_unavailable_using_lexical_rerank", error=str(exc))

    def _deduplicate_chunks(
        self,
        ranked_chunks: list[SourceCitation],
        limit: int,
    ) -> tuple[list[SourceCitation], int]:
        """Select Top-K diverse chunks by dropping near-duplicate overlapping passages."""
        selected: list[SourceCitation] = []
        selected_token_sets: list[set[str]] = []
        dropped = 0

        for chunk in ranked_chunks:
            if len(selected) >= limit:
                break
            chunk_tokens = _tokenize(chunk.excerpt)
            is_dup = any(
                _jaccard_similarity(chunk_tokens, existing) >= self._dedup_threshold
                for existing in selected_token_sets
            )
            if is_dup:
                dropped += 1
                continue
            selected.append(chunk)
            selected_token_sets.append(chunk_tokens)

        return selected, dropped

    def _score_with_arabic_lexical_rrf(
        self,
        query: str,
        candidates: list[SourceCitation],
    ) -> list[SourceCitation]:
        """Fast (<1ms) Arabic/English-aware lexical + title + RRF rank-blended scorer."""
        query_tokens = _tokenize(query)
        norm_query = _normalize_for_lexical(query)
        max_rrf = max((c.score for c in candidates), default=1.0) or 1.0

        scored: list[SourceCitation] = []
        for chunk in candidates:
            # Normalize upstream RRF score into [0, 1]
            rrf_norm = max(0.0, min(1.0, chunk.score / max_rrf))
            doc_tokens = _tokenize(chunk.excerpt)
            title_tokens = _tokenize(chunk.title)

            if query_tokens:
                body_overlap = len(query_tokens & doc_tokens) / len(query_tokens)
                title_overlap = len(query_tokens & title_tokens) / len(query_tokens)
            else:
                body_overlap = 0.0
                title_overlap = 0.0

            # Small bonus when an exact normalized query phrase appears verbatim in the passage
            phrase_bonus = 0.08 if (len(norm_query) >= 6 and norm_query in _normalize_for_lexical(chunk.excerpt)) else 0.0

            blended = min(
                1.0,
                round(0.55 * rrf_norm + 0.30 * body_overlap + 0.15 * title_overlap + phrase_bonus, 4),
            )
            scored.append(chunk.model_copy(update={"score": blended}))

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored

    def rerank_candidate_chunks(
        self,
        query: str,
        candidates: list[SourceCitation],
        *,
        top_k: int | None = None,
    ) -> list[SourceCitation]:
        """Score, calibrate, deduplicate, and return the highest-precision Top-K chunks."""
        if not candidates:
            return []

        t0 = time.perf_counter()
        limit = top_k or self._settings.rag_top_k_rerank
        mode = "arabic_lexical_rrf"
        scored: list[SourceCitation] = []

        if self._settings.reranker_enabled:
            self._lazy_load_reranker()
            if self._model is not None:
                try:
                    passages = [c.excerpt for c in candidates]
                    raw_scores = list(self._model.rerank(query, passages))
                    for chunk, raw_score in zip(candidates, raw_scores, strict=True):
                        val = float(raw_score)
                        # Calibrate raw logits outside [0, 1] using sigmoid
                        calibrated = val if 0.0 <= val <= 1.0 else _sigmoid(val)
                        scored.append(chunk.model_copy(update={"score": round(calibrated, 4)}))
                    scored.sort(key=lambda item: item.score, reverse=True)
                    mode = "cross_encoder"
                except Exception as exc:
                    logger.warning("cross_encoder_scoring_failed_fallback", error=str(exc))
                    scored = []

        if not scored:
            scored = self._score_with_arabic_lexical_rrf(query, candidates)

        # Apply minimum relevance floor while preserving at least the single best match
        min_score = self._settings.rag_min_score_threshold
        filtered = [c for c in scored if c.score >= min_score]
        if not filtered and scored:
            filtered = [scored[0]]

        final_chunks, dropped_dups = self._deduplicate_chunks(filtered, limit=limit)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)

        logger.info(
            "reranking_completed",
            mode=mode,
            candidates_in=len(candidates),
            candidates_out=len(final_chunks),
            duplicates_dropped=dropped_dups,
            top_score=final_chunks[0].score if final_chunks else 0.0,
            latency_ms=latency_ms,
        )
        return final_chunks