"""End-to-End Advanced RAG Pipeline Orchestrator for Nahdi Pharmacies (KSA)."""

import time
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import RateLimitExceededError
from app.core.logging import get_logger
from app.core.metrics import (
    GUARDRAIL_TRIGGERS_TOTAL,
    RAG_PIPELINE_LATENCY_SECONDS,
    RAG_REQUESTS_TOTAL,
    SEMANTIC_CACHE_EVENTS_TOTAL,
)
from app.memory.redis_client import RedisMemoryClient
from app.memory.tiered_memory_manager import TieredMemoryManager
from app.rag.dialect_engine import (
    build_nahdi_system_prompt,
    detect_language_and_dialect,
    normalize_arabic_text,
)
from app.rag.groq_client import GroqLLMClient
from app.rag.guardrails import evaluate_input_guardrails
from app.rag.qdrant_store import QdrantHybridStore
from app.rag.query_transformer import rewrite_and_expand_query
from app.rag.reranker import DocumentReranker
from app.schemas.chat import ArabicDialect, ChatRequest, ChatResponse, SourceCitation

logger = get_logger(__name__)


class AdvancedRAGPipeline:
    """Orchestrates every stage of the production Advanced RAG workflow:

    1. Rate-limit check (Redis)
    2. Load Tiered Memory (Redis L1 + PostgreSQL L2 + Rolling Summary)
    3. Detect User Language & Arabic Dialect (Saudi vs. Egyptian vs. MSA vs. English)
    4. Input Guardrails (Medical Emergency Escalation & Prompt-Injection Defense)
    5. Semantic/Normalized Response Cache Lookup (Redis)
    6. Conversational Query Rewriting + Multi-Query Expansion (Groq Fast Model)
    7. Hybrid Dense + Sparse RRF Retrieval (Qdrant)
    8. Cross-Encoder Reranking
    9. Grounded Dialect-Aware Generation (Groq Primary Model)
    10. Persist Turns, Update Rolling Summary, Record Metrics & Cache
    """

    def __init__(
        self,
        *,
        qdrant_store: QdrantHybridStore,
        groq_client: GroqLLMClient,
        reranker: DocumentReranker,
        memory_manager: TieredMemoryManager,
        redis_client: RedisMemoryClient,
    ) -> None:
        self._settings = get_settings()
        self._qdrant = qdrant_store
        self._groq = groq_client
        self._reranker = reranker
        self._memory = memory_manager
        self._redis = redis_client

    async def process_chat_request(
        self,
        db: AsyncSession,
        request: ChatRequest,
    ) -> ChatResponse:
        """Execute the full Advanced RAG pipeline and return a structured ChatResponse."""
        t0 = time.perf_counter()

        # 1. Rate limiting per session
        allowed = await self._redis.check_rate_limit(
            request.session_id,
            max_requests=self._settings.rate_limit_requests_per_minute,
        )
        if not allowed:
            raise RateLimitExceededError()

        # 2. Load tiered memory (Redis L1 + PostgreSQL L2)
        memory_state = await self._memory.load_tiered_conversation_memory(db, request.session_id)
        prev_dialect = (
            ArabicDialect(memory_state.preferred_dialect)
            if memory_state.preferred_dialect in {d.value for d in ArabicDialect}
            else None
        )

        # 3. Detect language & dialect (Saudi / Egyptian / MSA / English)
        dialect_profile = detect_language_and_dialect(
            message=request.message,
            user_phone=request.user_phone or memory_state.user_phone,
            previous_dialect=prev_dialect,
            force_dialect=request.force_dialect,
        )

        # 4. Evaluate medical & security guardrails
        guardrail = evaluate_input_guardrails(request.message, dialect_profile)
        if not guardrail.is_safe and guardrail.override_response:
            GUARDRAIL_TRIGGERS_TOTAL.labels(trigger_type=guardrail.blocked_reason or "unknown").inc()
            await self._memory.record_audit_event(
                db,
                session_id=request.session_id,
                channel=request.channel,
                event_type=guardrail.blocked_reason or "guardrail_block",
                details=request.message[:500],
            )
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            RAG_REQUESTS_TOTAL.labels(
                channel=request.channel,
                language=dialect_profile.language.value,
                dialect=dialect_profile.dialect.value,
                status="guardrail_override",
            ).inc()
            return ChatResponse(
                session_id=request.session_id,
                answer=guardrail.override_response,
                detected_language=dialect_profile.language,
                detected_dialect=dialect_profile.dialect,
                guardrail=guardrail,
                latency_ms=latency_ms,
                model_used="guardrail_policy",
            )

        # 5. Cache check (only for standalone first-turn or unambiguous queries without category filter)
        normalized_q = normalize_arabic_text(request.message)
        if not memory_state.recent_turns and not request.category_filter:
            cached = await self._redis.get_cached_response(
                normalized_q,
                dialect_profile.dialect.value,
                dialect_profile.language.value,
            )
            if cached:
                SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="hit").inc()
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                return ChatResponse(
                    session_id=request.session_id,
                    answer=cached["answer"],
                    detected_language=dialect_profile.language,
                    detected_dialect=dialect_profile.dialect,
                    rewritten_query=cached.get("rewritten_query"),
                    sources=[SourceCitation(**s) for s in cached.get("sources", [])],
                    guardrail=guardrail,
                    cache_hit=True,
                    latency_ms=latency_ms,
                    model_used=cached.get("model_used", self._settings.groq_primary_model),
                )
        SEMANTIC_CACHE_EVENTS_TOTAL.labels(result="miss").inc()

        # 6. Query Rewriting & Multi-Query Expansion
        t_rewrite = time.perf_counter()
        rewritten_query, expanded_queries = await rewrite_and_expand_query(
            groq_client=self._groq,
            user_message=request.message,
            recent_turns=memory_state.recent_turns,
            rolling_summary=memory_state.rolling_summary,
        )
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="query_rewrite").observe(
            time.perf_counter() - t_rewrite
        )

        # 7. Hybrid Dense + Sparse RRF Retrieval in Qdrant
        t_retrieve = time.perf_counter()
        candidates = await self._qdrant.hybrid_retrieve_documents(
            queries=expanded_queries,
            top_k=self._settings.rag_top_k_retrieval,
            category_filter=request.category_filter,
        )
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="qdrant_hybrid_retrieve").observe(
            time.perf_counter() - t_retrieve
        )

        # 8. Cross-Encoder Reranking
        t_rerank = time.perf_counter()
        top_sources = self._reranker.rerank_candidate_chunks(
            query=rewritten_query,
            candidates=candidates,
            top_k=self._settings.rag_top_k_rerank,
        )
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="rerank").observe(time.perf_counter() - t_rerank)

        # 9. Build grounded prompt & generate response via Groq
        llm_messages = self._assemble_llm_messages(
            system_prompt=build_nahdi_system_prompt(
                dialect_profile=dialect_profile,
                requires_pharmacist_disclaimer=guardrail.requires_pharmacist_disclaimer,
            ),
            rolling_summary=memory_state.rolling_summary,
            recent_turns=memory_state.recent_turns,
            sources=top_sources,
            user_message=request.message,
        )

        t_gen = time.perf_counter()
        answer = await self._groq.generate_chat_completion(
            messages=llm_messages,
            model=self._settings.groq_primary_model,
        )
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="groq_generation").observe(
            time.perf_counter() - t_gen
        )

        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        RAG_PIPELINE_LATENCY_SECONDS.labels(stage="total").observe(total_latency_ms / 1000.0)
        RAG_REQUESTS_TOTAL.labels(
            channel=request.channel,
            language=dialect_profile.language.value,
            dialect=dialect_profile.dialect.value,
            status="success",
        ).inc()

        # 10. Persist to PostgreSQL + Redis & trigger rolling summary if due
        await self._memory.save_turn_and_update_summary(
            db,
            session_id=request.session_id,
            channel=request.channel,
            user_message=request.message,
            assistant_message=answer,
            detected_language=dialect_profile.language.value,
            detected_dialect=dialect_profile.dialect.value,
            rewritten_query=rewritten_query,
            latency_ms=total_latency_ms,
            user_phone=request.user_phone,
            summarizer_fn=self._groq.summarize_conversation_history,
        )

        if not memory_state.recent_turns and not request.category_filter:
            await self._redis.set_cached_response(
                normalized_q,
                dialect_profile.dialect.value,
                dialect_profile.language.value,
                {
                    "answer": answer,
                    "rewritten_query": rewritten_query,
                    "sources": [s.model_dump() for s in top_sources],
                    "model_used": self._settings.groq_primary_model,
                },
            )

        return ChatResponse(
            session_id=request.session_id,
            answer=answer,
            detected_language=dialect_profile.language,
            detected_dialect=dialect_profile.dialect,
            rewritten_query=rewritten_query,
            sources=top_sources,
            guardrail=guardrail,
            cache_hit=False,
            latency_ms=total_latency_ms,
            model_used=self._settings.groq_primary_model,
        )

    async def stream_chat_request(
        self,
        db: AsyncSession,
        request: ChatRequest,
    ) -> AsyncGenerator[str, None]:
        """Stream grounded RAG tokens in real time and persist full turn on completion."""
        memory_state = await self._memory.load_tiered_conversation_memory(db, request.session_id)
        dialect_profile = detect_language_and_dialect(
            message=request.message,
            user_phone=request.user_phone,
            force_dialect=request.force_dialect,
        )
        guardrail = evaluate_input_guardrails(request.message, dialect_profile)
        if not guardrail.is_safe and guardrail.override_response:
            yield guardrail.override_response
            return

        rewritten_query, expanded_queries = await rewrite_and_expand_query(
            groq_client=self._groq,
            user_message=request.message,
            recent_turns=memory_state.recent_turns,
            rolling_summary=memory_state.rolling_summary,
        )
        candidates = await self._qdrant.hybrid_retrieve_documents(
            queries=expanded_queries,
            top_k=self._settings.rag_top_k_retrieval,
            category_filter=request.category_filter,
        )
        top_sources = self._reranker.rerank_candidate_chunks(
            query=rewritten_query,
            candidates=candidates,
            top_k=self._settings.rag_top_k_rerank,
        )

        llm_messages = self._assemble_llm_messages(
            system_prompt=build_nahdi_system_prompt(
                dialect_profile=dialect_profile,
                requires_pharmacist_disclaimer=guardrail.requires_pharmacist_disclaimer,
            ),
            rolling_summary=memory_state.rolling_summary,
            recent_turns=memory_state.recent_turns,
            sources=top_sources,
            user_message=request.message,
        )

        collected: list[str] = []
        async for token in self._groq.stream_chat_completion(messages=llm_messages):
            collected.append(token)
            yield token

        full_answer = "".join(collected).strip()
        if full_answer:
            await self._memory.save_turn_and_update_summary(
                db,
                session_id=request.session_id,
                channel=request.channel,
                user_message=request.message,
                assistant_message=full_answer,
                detected_language=dialect_profile.language.value,
                detected_dialect=dialect_profile.dialect.value,
                rewritten_query=rewritten_query,
                user_phone=request.user_phone,
                summarizer_fn=self._groq.summarize_conversation_history,
            )

    @staticmethod
    def _assemble_llm_messages(
        *,
        system_prompt: str,
        rolling_summary: str,
        recent_turns: list,
        sources: list[SourceCitation],
        user_message: str,
    ) -> list[dict[str, str]]:
        """Assemble grounded system prompt, rolling summary, retrieved context, and chat history."""
        context_blocks = []
        for idx, src in enumerate(sources, start=1):
            context_blocks.append(
                f"[Source {idx} | {src.title} | Category: {src.category} | Score: {src.score}]\n"
                f"{src.excerpt}"
            )
        retrieved_context = (
            "\n\n---\n\n".join(context_blocks)
            if context_blocks
            else "No matching documents were found in the Nahdi Knowledge Base."
        )

        full_system = (
            f"{system_prompt}\n\n"
            f"### Rolling Customer Memory Summary\n{rolling_summary or 'New conversation.'}\n\n"
            f"### Retrieved Nahdi Knowledge Base Context\n{retrieved_context}"
        )

        messages: list[dict[str, str]] = [{"role": "system", "content": full_system}]
        for turn in recent_turns[-8:]:
            messages.append({"role": turn.role, "content": turn.content})
        messages.append({"role": "user", "content": user_message})
        return messages
