```markdown
# Nahdi Pharmacies KSA — Advanced RAG System

Production-grade Retrieval-Augmented Generation (RAG) service built for Nahdi Pharmacies (KSA). The system handles multi-dialect customer inquiries (Saudi Arabic, Egyptian Arabic, and English) over WhatsApp Business and a Streamlit operational dashboard, backed by hybrid vector search, cross-encoder reranking, tiered conversational memory, and deterministic medical safety guardrails.

---

## System Architecture

```text
                        +----------------------+
                        |  WhatsApp Cloud API  | (Meta / Twilio Fallback)
                        |  Streamlit Dashboard |
                        +----------+-----------+
                                   |
                                   v
                        +----------------------+
                        |   FastAPI Gateway    | (Async, HMAC-SHA256, Rate Limit)
                        +----------+-----------+
                                   |
                   +---------------+---------------+
                   |                               |
                   v                               v
        +---------------------+         +---------------------+
        |  Safety Guardrails  |         |   L1 Memory (Redis) |
        | - Emergency (997/937)|         | - Sliding Window    |
        | - Prompt Injection  |         | - Response Cache    |
        +----------+----------+         | - Msg Idempotency   |
                   |                    +----------+----------+
                   v                               |
        +---------------------+                    |
        |   Query Rewriter    | (llama-3.1-8b)     |
        |  & Multi-Query Gen  |                    |
        +----------+----------+                    |
                   |                               |
                   v                               |
        +---------------------+                    |
        |   Qdrant Hybrid     |                    |
        | Dense (E5-Large) +  |                    |
        | Sparse (BM25) + RRF |                    |
        +----------+----------+                    |
                   |                               |
                   v                               |
        +---------------------+                    |
        |   Cross-Encoder     | (bge-reranker-v2-m3)
        |      Reranker       |                    |
        +----------+----------+                    |
                   |                               |
                   v                               v
        +---------------------+         +---------------------+
        |   LLM Generation    |<------->| L2 Memory (Postgres)|
        |  (llama-3.3-70b)    |         | - Rolling Summaries |
        +---------------------+         | - User Profiles     |
                                        | - Audit Logs        |
                                        +---------------------+

```

---

## Core Engineering Decisions

### 1. Retrieval Pipeline

* **Hybrid Search**: Combines dense semantic vectors (`intfloat/multilingual-e5-large`) with sparse lexical matching (`BM25`) inside Qdrant, fused via Reciprocal Rank Fusion (RRF) with metadata filtering by department and language.
* **Query Optimization**: Uses `llama-3.1-8b-instant` on Groq for low-latency query rewriting and multi-query expansion to handle dialectal variations and typos before retrieval.
* **Reranking**: Top-K candidates are rescored using `BAAI/bge-reranker-v2-m3` to maximize precision before context injection into `llama-3.3-70b-versatile`.

### 2. Tiered Memory & State Management

* **L1 — Redis 7.4**: Handles short-term sliding-window context, semantic/exact response caching, per-user rate limiting, and webhook message deduplication (idempotency keys) to prevent duplicate replies on Meta retries.
* **L2 — PostgreSQL 16 + Alembic**: Persists full conversation transcripts, user dialect preferences, automated rolling summaries for long-running sessions, and compliance audit logs.

### 3. Medical Safety & Security

* **Deterministic Emergency Routing**: Pre-generation classifier intercepts life-threatening symptoms and bypasses the LLM to immediately return Saudi Red Crescent (`997`) and Ministry of Health (`937`) emergency directives.
* **Clinical Boundaries**: Appends pharmacist consultation disclaimers for dosage, prescription, and drug-interaction queries.
* **Webhook & Input Hardening**: Enforces `HMAC-SHA256` signature verification on incoming Meta webhooks, read-receipt acknowledgments, and prompt-injection filtering.

---

## Tech Stack

| Layer | Technology |
| --- | --- |
| **API & Runtime** | FastAPI, Pydantic v2, Python 3.11+ (AsyncIO) |
| **LLM Inference** | Groq API (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`) |
| **Embeddings & Reranker** | `intfloat/multilingual-e5-large`, `BM25`, `BAAI/bge-reranker-v2-m3` |
| **Vector Store** | Qdrant (Dense + Sparse Hybrid Collections) |
| **Memory & Persistence** | Redis 7.4 (L1), PostgreSQL 16 + Alembic (L2) |
| **Messaging** | Meta WhatsApp Cloud API (Primary), Twilio WhatsApp (Fallback) |
| **UI / Ops Dashboard** | Streamlit (Live dialect testing, KB ingestion, memory inspection) |
| **Observability & Ops** | Structlog (JSON), Prometheus (`/metrics`), Docker Compose, Pytest |

---

## Quick Start

### Prerequisites

* Docker Engine & Docker Compose v2
* Groq API Key
* Meta WhatsApp Cloud API credentials (or Twilio sandbox credentials)

### 1. Clone & Configure Environment

```bash
git clone <repository-url>
cd nahdi-rag-production
cp .env.example .env

```

Update the required keys in `.env`:

| Variable | Description |
| --- | --- |
| `GROQ_API_KEY` | Groq API key for generation and query rewriting |
| `POSTGRES_URL` | PostgreSQL connection string |
| `REDIS_URL` | Redis connection string |
| `QDRANT_URL` | Qdrant instance URL (default: `http://qdrant:6333`) |
| `WHATSAPP_PROVIDER` | `meta` or `twilio` |
| `META_VERIFY_TOKEN` | Webhook verification token for Meta |
| `META_APP_SECRET` | App secret for `HMAC-SHA256` payload verification |
| `META_ACCESS_TOKEN` | Permanent/system-user token for sending messages |
| `META_PHONE_NUMBER_ID` | WhatsApp Business phone number ID |

### 2. Start Services

```bash
docker compose up -d --build

```

### 3. Ingest Knowledge Base

Index the Nahdi Pharmacies knowledge base (PDF/DOCX/JSON/CSV) into Qdrant:

```bash
docker compose exec api python -m scripts.ingest_nahdi_kb

```

---

## Local Endpoints

| Service | URL | Purpose |
| --- | --- | --- |
| **API Docs (Swagger)** | `http://localhost:8000/docs` | Interactive OpenAPI specification |
| **Prometheus Metrics** | `http://localhost:8000/metrics` | Latency, cache hit ratio, and request counters |
| **Streamlit Dashboard** | `http://localhost:8501` | Chat testing, document upload, and memory inspection |
| **Qdrant Dashboard** | `http://localhost:6333/dashboard` | Vector collection & payload inspection |

---

## Testing & Maintenance

Run the test suite inside the API container:

```bash
docker compose exec api pytest -v

```

Run database migrations (Alembic):

```bash
docker compose exec api alembic upgrade head

```

Inspect structured JSON logs:

```bash
docker compose logs -f api

```

---

## Documentation

* Detailed architecture, data flow, and failure modes: [`docs/SYSTEM_DESIGN.md`](https://www.google.com/search?q=docs/SYSTEM_DESIGN.md)

```
<<<<<<< HEAD
=======

---.

```
>>>>>>> 281f59ce17d8f84fc67f8d55bd15164567704713
