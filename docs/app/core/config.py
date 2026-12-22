"""Centralized Pydantic v2 application settings (Production v2 with Vision, Caching & Pagination)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Validated runtime configuration for the Nahdi Advanced RAG platform."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Application ---
    app_name: str = "Nahdi Pharmacy Advanced RAG"
    app_env: Literal["development", "staging", "production"] = "production"
    app_debug: bool = False
    api_v1_prefix: str = "/api/v1"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_secret_key: str = "change-me-to-a-strong-random-secret-key"
    allowed_origins: str = "http://localhost:8501,http://127.0.0.1:8501"
    log_level: str = "INFO"

    # --- Groq LLM & Vision ---
    groq_api_key: str = ""
    groq_primary_model: str = "llama-3.3-70b-versatile"
    groq_fast_model: str = "llama-3.1-8b-instant"
    groq_vision_model: str = "meta-llama/llama-4-scout-17b-16e-instruct"
    groq_temperature: float = Field(default=0.2, ge=0.0, le=1.5)
    groq_max_tokens: int = Field(default=1024, ge=64, le=8192)
    groq_timeout_seconds: int = Field(default=30, ge=5, le=120)

    # --- Image Optimization (WebP Compression & Resize) ---
    image_max_dimension: int = Field(default=1024, ge=256, le=2048)
    image_webp_quality: int = Field(default=80, ge=40, le=95)
    image_max_upload_mb: int = Field(default=10, ge=1, le=25)

    # --- Embeddings & Reranking ---
    embedding_provider: Literal["fastembed", "hash_fallback"] = "fastembed"
    embedding_model_name: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_dimension: int = 384
    sparse_embedding_model: str = "Qdrant/bm25"
    reranker_enabled: bool = False
    reranker_model_name: str = "BAAI/bge-reranker-v2-m3"

    # --- Qdrant Vector Database ---
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""
    qdrant_collection_name: str = "nahdi_pharmacy_kb"
    rag_top_k_retrieval: int = Field(default=12, ge=1, le=50)
    rag_top_k_rerank: int = Field(default=5, ge=1, le=20)
    rag_min_score_threshold: float = Field(default=0.25, ge=0.0, le=1.0)
    rag_enable_query_rewrite: bool = True
    rag_enable_multi_query: bool = True
    rag_enable_hybrid_search: bool = True

    # --- PostgreSQL ---
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "nahdi_rag"
    postgres_password: str = "nahdi_secure_password_change_me"
    postgres_db: str = "nahdi_rag_db"
    database_url: str = (
        "postgresql+asyncpg://nahdi_rag:nahdi_secure_password_change_me@localhost:5432/nahdi_rag_db"
    )

    # --- Redis, Caching & Memory ---
    redis_url: str = "redis://localhost:6379/0"
    memory_short_term_window: int = Field(default=10, ge=2, le=50)
    memory_summary_trigger_turns: int = Field(default=12, ge=4, le=100)
    memory_ttl_seconds: int = Field(default=86400, ge=60)
    semantic_cache_ttl_seconds: int = Field(default=1800, ge=60)
    static_cache_ttl_seconds: int = Field(default=60, ge=10)
    rate_limit_requests_per_minute: int = Field(default=30, ge=1)

    # --- WhatsApp Business Integration (Bound to 01024438012 / +201024438012) ---
    whatsapp_provider: Literal["meta", "twilio"] = "meta"
    whatsapp_business_number: str = "01024438012"
    whatsapp_business_number_e164: str = "+201024438012"
    whatsapp_verify_token: str = "nahdi_whatsapp_verify_token_01024438012"
    meta_whatsapp_access_token: str = ""
    meta_whatsapp_phone_number_id: str = ""
    meta_whatsapp_app_secret: str = ""
    meta_whatsapp_api_version: str = "v21.0"
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_whatsapp_from: str = "whatsapp:+201024438012"

    # --- Optional Langfuse ---
    langfuse_enabled: bool = False
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    @computed_field
    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
