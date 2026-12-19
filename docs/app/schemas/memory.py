"""Pydantic v2 schemas for tiered conversational memory and server-side pagination."""

from datetime import datetime

from pydantic import BaseModel, Field


class ConversationTurnSchema(BaseModel):
    """Single user or assistant turn stored in Redis/PostgreSQL."""

    role: str
    content: str
    detected_language: str | None = None
    detected_dialect: str | None = None
    latency_ms: float | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class SessionMemoryResponse(BaseModel):
    """Full memory view for a session: profile, rolling summary, and recent turns."""

    session_id: str
    user_phone: str | None = None
    preferred_language: str | None = None
    preferred_dialect: str | None = None
    rolling_summary: str = ""
    total_turns: int = 0
    recent_turns: list[ConversationTurnSchema] = Field(default_factory=list)


class PaginatedMessagesResponse(BaseModel):
    """Server-side paginated message list (20 items/page by default; never SELECT * all rows)."""

    session_id: str
    items: list[ConversationTurnSchema] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 20
    total_pages: int = 1
    has_next: bool = False
    has_prev: bool = False
