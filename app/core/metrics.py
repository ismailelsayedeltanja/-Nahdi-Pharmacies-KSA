"""Prometheus observability metrics for RAG pipeline, LLM latency, and WhatsApp traffic."""

from prometheus_client import Counter, Histogram

RAG_REQUESTS_TOTAL = Counter(
    "nahdi_rag_requests_total",
    "Total number of RAG chat requests processed",
    ["channel", "language", "dialect", "status"],
)

RAG_PIPELINE_LATENCY_SECONDS = Histogram(
    "nahdi_rag_pipeline_latency_seconds",
    "End-to-end latency of the Advanced RAG pipeline in seconds",
    ["stage"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0),
)

SEMANTIC_CACHE_EVENTS_TOTAL = Counter(
    "nahdi_rag_cache_events_total",
    "Semantic response cache hits and misses",
    ["result"],
)

GUARDRAIL_TRIGGERS_TOTAL = Counter(
    "nahdi_rag_guardrail_triggers_total",
    "Count of medical safety or security guardrail activations",
    ["trigger_type"],
)

WHATSAPP_MESSAGES_TOTAL = Counter(
    "nahdi_whatsapp_messages_total",
    "Total inbound and outbound WhatsApp messages",
    ["direction", "provider", "status"],
)
