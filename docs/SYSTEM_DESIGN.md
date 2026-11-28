# System Design Document — Nahdi Pharmacies Production Advanced RAG Platform

## 1. High-Level Architecture

```mermaid
flowchart LR
    WA[WhatsApp Business<br/>01024438012] -->|Webhook HMAC-SHA256| API[FastAPI Async Gateway]
    UI[Streamlit Admin & Chat UI] -->|REST / SSE| API

    subgraph Core["Advanced RAG Orchestrator (app/rag/pipeline.py)"]
        RL[Redis Rate Limiter<br/>& Idempotency] --> MEM[Tiered Memory Manager]
        MEM --> DIA[Dialect & Language Engine<br/>Saudi / Egyptian / MSA / EN]
        DIA --> GRD[Medical & Security Guardrails<br/>997/937 Emergency + Rx + Injection]
        GRD --> CACHE[Redis Normalized Cache]
        CACHE -->|Miss| QRW[Query Rewriter &<br/>Multi-Query Expander<br/>Groq Llama-3.1-8B]
        QRW --> HYB[Qdrant Hybrid Search<br/>Dense E5-Large + Sparse BM25 + RRF]
        HYB --> RRK[Cross-Encoder Reranker<br/>BGE-Reranker-v2-m3]
        RRK --> GEN[Grounded Generator<br/>Groq Llama-3.3-70B]
    end

    API --> Core
    MEM <--> REDIS[(Redis 7.4<br/>L1 Sliding Window + Cache)]
    MEM <--> PG[(PostgreSQL 16<br/>L2 Full History + Profiles + Rolling Summary + Audit Logs)]
    HYB <--> QDRANT[(Qdrant 1.12<br/>Hybrid Dense+Sparse Collection)]
    API --> PROM[Prometheus /metrics + Structlog JSON]
```

## 2. Why This Stack? (Modern Production Rationale)

| Layer | Technology | Production Purpose |
| :--- | :--- | :--- |
| **API Layer** | FastAPI + Pydantic v2 + Uvicorn | Async I/O, strict schema validation, OpenAPI docs, background webhook workers |
| **Vector DB** | Qdrant (Dense + Sparse RRF) | Native hybrid semantic + lexical (BM25) search with metadata payload filtering |
| **Embeddings** | `intfloat/multilingual-e5-large` + `Qdrant/bm25` | Top-tier Arabic (Saudi/Egyptian/MSA) + English cross-lingual retrieval |
| **Reranker** | `BAAI/bge-reranker-v2-m3` | High-precision multilingual Cross-Encoder reranking before LLM context injection |
| **LLM Inference** | Groq (`llama-3.3-70b-versatile` + `llama-3.1-8b-instant`) | Sub-second LPU inference: 8B for query rewriting/summarization, 70B for final grounded answers |
| **Tiered Memory** | Redis 7.4 (L1) + PostgreSQL 16 (L2) | Sub-ms sliding window + permanent history + rolling LLM summarization + user dialect profiles |
| **Channel** | Meta WhatsApp Cloud API + Twilio fallback (`01024438012`) | HMAC-SHA256 verification, Redis message deduplication, read receipts, async background dispatch |
| **Observability** | Structlog JSON + Prometheus `/metrics` | Request correlation IDs, per-stage latency histograms, cache hit ratio, guardrail counters |

## 3. Tiered Memory Architecture

1. **L1 Working Memory (Redis Lists, TTL 24h)**: Stores the most recent `N=10` turns per `session_id` (`wa:+201024438012`, `st-...`) for sub-millisecond reads.
2. **L2 Persistent Memory (PostgreSQL 16 via async SQLAlchemy 2.0 + Alembic)**:
   - `user_profiles`: Tracks normalized phone number, preferred language, and preferred Arabic dialect.
   - `conversation_sessions`: Stores `rolling_summary` and `turn_count`.
   - `conversation_messages`: Full immutable turn history with rewritten queries and latency metrics.
   - `audit_logs`: Compliance log for medical emergency escalations and guardrail blocks.
3. **Rolling Summarization**: Every `12` turns, Groq `llama-3.1-8b-instant` compresses older context into `rolling_summary` so long customer conversations never overflow the LLM context window.

## 4. Dialect & Language Adaptation Pipeline

1. **Script Detection**: Detects Arabic vs. English vs. other scripts.
2. **Dialect Classifier**: Matches curated Saudi/Khaliji (`ابغى`, `وش`, `يا طويل العمر`, `بكم`, `وين`) vs. Egyptian (`عايز`, `ازيك`, `بكام`, `فين`, `دلوقتي`) markers with Arabic orthographic normalization.
3. **Continuity & Phone Tie-Breaker**: Falls back to previous session dialect, then phone prefix (`+20` -> Egyptian, `+966` -> Saudi), defaulting to polite Saudi dialect for Nahdi KSA.
4. **Persona Injection**: Dynamically injects Nahdi Pharmacies KSA tone, grounding constraints, and optional pharmacist consultation disclaimers.

## 5. Production Scaling & Latency Budget

- **Target P95 Latency**: `< 1.8s` (Cache Hit: `< 40ms`).
  - Query Rewrite (Groq 8B): ~180ms
  - Qdrant Hybrid RRF Search: ~45ms
  - Reranking: ~120ms
  - Groq 70B Generation: ~650ms
- **Horizontal Scaling**: FastAPI workers are stateless (all session state lives in Redis & PostgreSQL); scale API replicas behind Nginx/Cloudflare/ALB with `/api/v1/health/ready` probes.
