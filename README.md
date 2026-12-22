# Nahdi Pharmacies KSA — Advanced RAG System

Production-grade Retrieval-Augmented Generation (RAG) service built for Nahdi Pharmacies (KSA). The system handles multi-dialect customer inquiries (Saudi Arabic, Egyptian Arabic, and English) over WhatsApp Business and a Streamlit operational dashboard, backed by hybrid vector search, cross-encoder reranking, tiered conversational memory, and deterministic medical safety guardrails.



###
Nahdi Pharmacy RAG Assistant is a FastAPI and Qdrant assistant built for answering pharmacy and medication questions in Saudi Arabic, Egyptian Arabic, or English. It runs inside Docker on Python 3.11 and uses FastEmbed for hybrid retrieval in Qdrant, combining dense vectors from intfloat/multilingual-e5-large with sparse BM25 vectors from Qdrant/bm25 and reranking the top matches with BAAI/bge-reranker-v2-m3 so exact drug names and dosages do not get lost. Answers are generated through Groq using llama-3.3-70b-versatile for main replies and llama-3.1-8b-instant for lighter tasks like query rewriting, with urgent medical prompts routed to Saudi emergency numbers 997 and 937.
###
The backend keeps two layers of memory using Redis for recent session context, caching, and rate limiting alongside PostgreSQL with async SQLAlchemy and asyncpg for full message logs and rolling summaries. It also supports uploading medication photos on the vision chat endpoint where Pillow compresses images to WebP, and it is wired to handle WhatsApp Business webhooks through either Meta Cloud API or Twilio. For custom knowledge bases, the streaming ingest endpoint accepts PDF, DOCX, JSON, CSV, MD, and TXT files, chunks them, embeds and upserts them in batches of up to 16 chunks, and sends live NDJSON progress updates to the Streamlit sidebar from 0% to 100% rather than freezing on a static spinner.
###
Before starting containers, the local check.ps1 script checks UTF-8 encoding, Python syntax, Ruff rules for Python 3.11 and security, secret leaks, mypy types, Docker Compose configuration, and pytest unit tests. Note that image-only scanned PDFs do not have extractable text and get rejected until OCR is applied, and no API keys or phone numbers are hardcoded in the repository.
###
To run the project on Windows, make sure Docker Desktop is open and create a .env file in the project root with your own values for APP_ENV, GROQ_API_KEY, ADMIN_API_KEY, POSTGRES_USER, POSTGRES_PASSWORD, and POSTGRES_DB, along with optional WhatsApp variables if you are connecting a number. Once the .env file is in place, open PowerShell in the root folder and run .\run_all.ps1 to start everything. If you change a Dockerfile or update requirements.txt and want a clean rebuild, run .\run_all.ps1 -ForceRebuild instead. You can also run .\check.ps1 on its own before pushing changes.
###
After startup, the Streamlit chat and live file upload interface is available at http://localhost:8501, the FastAPI interactive docs are at http://localhost:8000/docs, the service readiness check is at http://localhost:8000/api/v1/health/ready, and Prometheus metrics are at http://localhost:8000/metrics. If you leave ADMIN_API_KEY empty during local development, ingestion and reset endpoints stay open with a warning in the logs, so make sure to set it and place the docs and metrics endpoints behind a proxy or firewall before exposing the server publicly.


## System Architecture
## Core Engineering Decisions
### 1. Retrieval Pipeline

*Hybrid Search**: Combines dense semantic vectors (`intfloat/multilingual-e5-large`) with sparse lexical matching (`BM25`) inside Qdrant, fused via Reciprocal Rank Fusion (RRF) with metadata filtering by department and language.
*Query Optimization**: Uses `llama-3.1-8b-instant` on Groq for low-latency query rewriting and multi-query expansion to handle dialectal variations and typos before retrieval.
*Reranking**: Top-K candidates are rescored using `BAAI/bge-reranker-v2-m3` to maximize precision before context injection into `llama-3.3-70b-versatile`.

### 2. Tiered Memory & State Management

* **L1 — Redis 7.4**: Handles short-term sliding-window context, semantic/exact response caching, per-user rate limiting, and webhook message deduplication (idempotency keys) to prevent duplicate replies on Meta retries.
*L2 — PostgreSQL 16 + Alembic**: Persists full conversation transcripts, user dialect preferences, automated rolling summaries for long-running sessions, and compliance audit logs.

### 3. Medical Safety & Security

*Deterministic Emergency Routing**: Pre-generation classifier intercepts life-threatening symptoms and bypasses the LLM to immediately return Saudi Red Crescent (`997`) and Ministry of Health (`937`) emergency directives.
*Clinical Boundaries**: Appends pharmacist consultation disclaimers for dosage, prescription, and drug-interaction queries.
*Webhook & Input Hardening**: Enforces `HMAC-SHA256` signature verification on incoming Meta webhooks, read-receipt acknowledgments, and prompt-injection filtering.



## Tech Stack

 Layer | Technology |
*API & Runtime** | FastAPI, Pydantic v2, Python 3.11+ (AsyncIO) |
*LLM Inference** | Groq API (`llama-3.3-70b-versatile`, `llama-3.1-8b-instant`) |
*Embeddings & Reranker** | `intfloat/multilingual-e5-large`, `BM25`, `BAAI/bge-reranker-v2-m3` |
*Vector Store** | Qdrant (Dense + Sparse Hybrid Collections) |
*Memory & Persistence** | Redis 7.4 (L1), PostgreSQL 16 + Alembic (L2) |
*Messaging** | Meta WhatsApp Cloud API (Primary), Twilio WhatsApp (Fallback) |
*UI / Ops Dashboard** | Streamlit (Live dialect testing, KB ingestion, memory inspection) |
*Observability & Ops** | Structlog (JSON), Prometheus (`/metrics`), Docker Compose, Pytest |



## Quick Start

### Prerequisites

* Docker Engine & Docker Compose v2
* Groq API Key
* Meta WhatsApp Cloud API credentials (or Twilio sandbox credentials)

### 1. Clone & Configure Environment

git clone <repository-url>
cd nahdi-rag-production
cp .env.example .env


Update the required keys in .env

                Variable | Description |
 `GROQ_API_KEY` | Groq API key for generation and query rewriting |
 `POSTGRES_URL` | PostgreSQL connection string |
 `REDIS_URL` | Redis connection string |
 `QDRANT_URL` | Qdrant instance URL (default: `http://qdrant:6333`) |
 `WHATSAPP_PROVIDER` | `meta` or `twilio` |
 `META_VERIFY_TOKEN` | Webhook verification token for Meta |
 `META_APP_SECRET` | App secret for `HMAC-SHA256` payload verification |
 `META_ACCESS_TOKEN` | Permanent/system-user token for sending messages |
 `META_PHONE_NUMBER_ID` | WhatsApp Business phone number ID |

### 2. Start Services


docker compose up -d --build


### 3. Ingest Knowledge Base

Index the Nahdi Pharmacies knowledge base (PDF/DOCX/JSON/CSV) into Qdrant:

docker compose exec api python -m scripts.ingest_nahdi_kb



## Local Endpoints

 Service | URL | Purpose |
 **API Docs (Swagger)** | `http://localhost:8000/docs` | Interactive OpenAPI specification |
 **Prometheus Metrics** | `http://localhost:8000/metrics` | Latency, cache hit ratio, and request counters |
 **Streamlit Dashboard** | `http://localhost:8501` | Chat testing, document upload, and memory inspection |
 **Qdrant Dashboard** | `http://localhost:6333/dashboard` | Vector collection & payload inspection |


## Testing & Maintenance

Run the test suite inside the API container:
docker compose exec api pytest -v


Run database migrations (Alembic):
docker compose exec api alembic upgrade head


Inspect structured JSON logs:
docker compose logs -f api



