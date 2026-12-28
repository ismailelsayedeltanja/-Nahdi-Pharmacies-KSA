# Nahdi Pharmacies KSA — Advanced RAG System

Production-grade Retrieval-Augmented Generation (RAG) and Vision assistant built for Nahdi Pharmacies (KSA). The platform handles multi-dialect customer inquiries (Saudi Arabic, Egyptian Arabic, and English) over WhatsApp Business and a bilingual Streamlit interface, backed by hybrid vector search, cross-encoder reranking, tiered conversational memory, and deterministic medical safety guardrails.

---

## System Architecture

```text
                       Channels Layer
        ├── Streamlit Bilingual UI (streamlit_app/app.py)
        └── WhatsApp Business (Meta Cloud / Twilio — app/api/v1/whatsapp.py)
                             │
                             ▼
[API & Gateway Layer]  (FastAPI: app/main.py — app/api/v1/*)
        ├── Security, Rate Limits & Admin Auth (app/core/security.py)
        ├── Observability: JSON Structlog & Prometheus (logging.py, metrics.py)
        └── Dependency Injection Container (app/api/dependencies.py)
                      │                          │
                      ▼                          ▼
[Tiered Memory Layer]                 [RAG & Vision Orchestration] (app/rag/)
  ├── L1 Cache / Sliding Window:       1. Guardrails (guardrails.py) — Emergency & Injection defense
  │     Redis 7.4 (redis_client.py)    2. Vision Packaging Reader (vision_service.py) — WebP + Groq Vision
  └── L2 Persistent Store:             3. Dialect Engine (dialect_engine.py) — Saudi / Egyptian / English
        PostgreSQL 16 + Alembic        4. Query Transformer (query_transformer.py) — Rewrite & Expand
        (tiered_memory_manager.py)     5. Hybrid Retrieval (embeddings.py + qdrant_store.py) — Dense + BM25 RRF
                                       6. Reranking & Generation (reranker.py + groq_client.py)
```

---

## Core Engineering Capabilities

### 1. Hybrid Retrieval & Reranking
- **Hybrid Search**: Combines dense semantic vectors (`intfloat/multilingual-e5-large`) with sparse lexical matching (`Qdrant/bm25`) inside Qdrant, fused via Reciprocal Rank Fusion (RRF) with metadata filtering by category and language.
- **Query Optimization**: Uses `llama-3.1-8b-instant` on Groq for low-latency follow-up rewriting and bilingual multi-query expansion before retrieval.
- **Cross-Encoder Reranking**: Top-K candidates are rescored using `BAAI/bge-reranker-v2-m3` before context injection into `llama-3.3-70b-versatile`.

### 2. Medication Photo Vision (`/api/v1/chat/vision`)
- Compresses uploaded mobile photos off the event loop into lightweight WebP (`<= 1024px`), strips EXIF/GPS metadata for patient privacy, and guards against decompression bombs.
- Extracts visibly printed product details via Groq Vision (`meta-llama/llama-4-scout-17b-16e-instruct`) and grounds the final answer through the full Advanced RAG pipeline and SFDA guardrails.

### 3. Tiered Memory & State Management
- **L1 — Redis 7.4**: Short-term sliding-window context, response caching, per-session rate limiting, and webhook idempotency keys to prevent duplicate replies on retries.
- **L2 — PostgreSQL 16 + Alembic**: Persists conversation transcripts, user dialect profiles, automated rolling summaries for long sessions, and compliance audit logs.

### 4. Medical Safety & Production Security
- **Deterministic Emergency Routing**: Pre-generation classifier intercepts life-threatening symptoms and bypasses the LLM to immediately return Saudi Red Crescent (`997`) and Ministry of Health (`937`) directives.
- **Clinical Boundaries**: Appends pharmacist consultation disclaimers for dosage, pregnancy, prescription, and drug-interaction queries.
- **Hardening**: Enforces `HMAC-SHA256` signature verification on Meta webhooks, `X-API-Key` (`ADMIN_API_KEY`) protection on ingestion and memory admin routes, non-root immutable Docker containers, and isolated `edge_net` / `backend_net` networks.

---

## Tech Stack

| Layer | Technology |
| --- | --- |
| **API & Runtime** | FastAPI, Pydantic v2, Python 3.11+ (AsyncIO, SSE, NDJSON Streaming) |
| **LLM & Vision** | Groq API (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`, `llama-4-scout-17b-16e-instruct`) |
| **Embeddings & Reranker** | FastEmbed (`intfloat/multilingual-e5-large`, `Qdrant/bm25`, `BAAI/bge-reranker-v2-m3`) |
| **Vector Store** | Qdrant `v1.12.5` (Dense + Sparse Hybrid Collections) |
| **Memory & Persistence** | Redis `7.4` (L1), PostgreSQL `16` + SQLAlchemy Async + Alembic (L2) |
| **Messaging** | Meta WhatsApp Cloud API (Primary), Twilio WhatsApp (Fallback) |
| **UI / Ops Dashboard** | Bilingual RTL/LTR Streamlit (Chat, Medication Vision, Live Progress KB Upload) |
| **Observability & Quality** | Structlog (JSON), Prometheus (`/metrics`), Ruff (SAST), Mypy, Pytest, Docker Compose |

---

## Quick Start

### Prerequisites
- Docker Engine & Docker Compose v2
- Groq API Key
- Optional: Meta WhatsApp Cloud API or Twilio credentials

### 1. Clone & Configure Environment

```bash
git clone <repository-url>
cd nahdi-rag-production
cp .env.example .env
```

Generate strong random keys (64-char hex) for `API_SECRET_KEY`, `ADMIN_API_KEY`, and `WHATSAPP_VERIFY_TOKEN`:

```bash
python -c "import secrets; [print(secrets.token_hex(32)) for _ in range(3)]"
```

Update the key variables in `.env`:

| Variable | Description |
| --- | --- |
| `GROQ_API_KEY` | Groq API key for chat generation, query rewriting, and Vision |
| `API_SECRET_KEY` | Secret application key (required in production, 16+ chars) |
| `ADMIN_API_KEY` | Protects `/api/v1/ingest/*` and `/api/v1/memory/*` routes (also forwarded to Streamlit) |
| `POSTGRES_PASSWORD` | Strong PostgreSQL password (`config.py` builds `DATABASE_URL` automatically with URL escaping) |
| `WHATSAPP_PROVIDER` | `meta` (default) or `twilio` |
| `WHATSAPP_VERIFY_TOKEN` | Webhook verification token for Meta |
| `META_WHATSAPP_APP_SECRET` | App secret for `HMAC-SHA256` Meta webhook signature verification |
| `META_WHATSAPP_ACCESS_TOKEN` | Permanent/system-user token for sending Meta WhatsApp messages |
| `META_WHATSAPP_PHONE_NUMBER_ID` | WhatsApp Business phone number ID (not App ID) |
| `ENABLE_API_DOCS` | Set `true` to expose `/docs` in production (default: `false`) |

### 2. Start Services

Production stack (Qdrant, PostgreSQL, Redis, FastAPI, Streamlit):

```bash
docker compose up -d --build
```

Optional local dev stack with `ngrok` tunnel for testing WhatsApp webhooks:

```bash
docker compose --profile dev up -d --build
```

### 3. Seed Knowledge Base

Index the default Nahdi knowledge base (or pass `--path <file_or_dir>`, `--reset`, `--dry-run`):

```bash
docker compose exec api python -m scripts.ingest_nahdi_kb
```

---

## Local Endpoints

Services bind to `127.0.0.1` by default (override via `API_BIND_IP` / `STREAMLIT_BIND_IP` in `.env` if exposing directly).

| Service | URL | Purpose |
| --- | --- | --- |
| **Health Ready** | `http://127.0.0.1:8000/api/v1/health/ready` | Live dependency status (Qdrant, PostgreSQL, Redis) |
| **Chat & Vision API** | `http://127.0.0.1:8000/api/v1/chat` | Text RAG, `/chat/vision`, and `/chat/stream` (SSE) |
| **API Docs (Swagger)** | `http://127.0.0.1:8000/docs` | OpenAPI docs (requires `APP_ENV=development` or `ENABLE_API_DOCS=true`) |
| **Prometheus Metrics** | `http://127.0.0.1:8000/metrics` | Latency histograms, cache hit ratios, and guardrail counters |
| **Streamlit Dashboard** | `http://127.0.0.1:8501` | Bilingual chat, medication photo upload, and streaming KB indexing |
| **Qdrant Dashboard** | `http://127.0.0.1:6333/dashboard` | Vector collection & payload inspection |

---

## Testing, Quality & Maintenance

Run code quality checks and unit tests locally:

```bash
ruff check app scripts streamlit_app tests
mypy app scripts
pytest -v
```

Run the live end-to-end RAG evaluation harness against a running API:

```bash
python -m scripts.evaluate_rag
```

Run database migrations (Alembic) inside the API container:

```bash
docker compose exec api alembic upgrade head
```

Inspect structured JSON logs:

```bash
docker compose logs -f api streamlit
```

---

## Documentation

- Architecture, data flow, and failure modes: [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md)
