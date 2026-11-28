"""Pydantic v2 schemas for tiered conversational memory inspection."""

from datetime import datetime

from pydantic import BaseModel, Field


class ConversationTurnSchema(BaseModel):
    """Single user or assistant turn stored in Redis/PostgreSQL."""

    role: str
    content: str
    detected_language: str | None = None
    detected_dialect: str | None = None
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
