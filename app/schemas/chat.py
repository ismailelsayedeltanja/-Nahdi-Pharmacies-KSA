"""Pydantic v2 schemas for chat, dialect detection, citations, and guardrails."""

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SupportedLanguage(str, Enum):
    ARABIC = "ar"
    ENGLISH = "en"
    OTHER = "other"


class ArabicDialect(str, Enum):
    SAUDI = "saudi"
    EGYPTIAN = "egyptian"
    MSA = "msa"
    NOT_APPLICABLE = "n/a"


class DialectProfile(BaseModel):
    """Detected language and dialect of an incoming user message."""

    language: SupportedLanguage = SupportedLanguage.ARABIC
    dialect: ArabicDialect = ArabicDialect.SAUDI
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    matched_signals: list[str] = Field(default_factory=list)


class GuardrailDecision(BaseModel):
    """Outcome of medical safety and prompt-injection guardrail evaluation."""

    is_safe: bool = True
    requires_pharmacist_disclaimer: bool = False
    is_medical_emergency: bool = False
    blocked_reason: str | None = None
    override_response: str | None = None


class SourceCitation(BaseModel):
    """Retrieved and reranked knowledge-base chunk returned as grounding evidence."""

    chunk_id: str
    title: str
    category: str
    score: float
    excerpt: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class ChatRequest(BaseModel):
    """Inbound chat request from API, Streamlit, or WhatsApp."""

    session_id: str = Field(..., min_length=2, max_length=128, description="Unique conversation/user session ID")
    message: str = Field(..., min_length=1, max_length=4000, description="User message text")
    channel: str = Field(default="api", description="Originating channel: api, streamlit, whatsapp")
    user_phone: str | None = Field(default=None, description="Optional phone number for WhatsApp/CRM profile")
    category_filter: str | None = Field(default=None, description="Optional Qdrant metadata category filter")
    force_dialect: ArabicDialect | None = Field(
        default=None,
        description="Optional override for testing specific dialect behavior",
    )


class ChatResponse(BaseModel):
    """Structured Advanced RAG response with dialect metadata, citations, and latency breakdown."""

    session_id: str
    answer: str
    detected_language: SupportedLanguage
    detected_dialect: ArabicDialect
    rewritten_query: str | None = None
    sources: list[SourceCitation] = Field(default_factory=list)
    guardrail: GuardrailDecision = Field(default_factory=GuardrailDecision)
    cache_hit: bool = False
    latency_ms: float = 0.0
    model_used: str = ""
    timestamp: datetime = Field(default_factory=datetime.utcnow)
