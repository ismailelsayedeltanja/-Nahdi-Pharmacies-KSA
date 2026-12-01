"""Async SQLAlchemy 2.0 ORM models with production composite indexes to eliminate full table scans."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative base for all Nahdi RAG database tables."""


class UserProfile(Base):
    """Persistent customer profile keyed by normalized phone number."""

    __tablename__ = "user_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    phone_number: Mapped[str | None] = mapped_column(String(32), unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(128))
    preferred_language: Mapped[str] = mapped_column(String(16), default="ar")
    preferred_dialect: Mapped[str] = mapped_column(String(16), default="saudi")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    sessions: Mapped[list["ConversationSession"]] = relationship(
        back_populates="user_profile", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("ix_user_profiles_lang_dialect", "preferred_language", "preferred_dialect"),
    )


class ConversationSession(Base):
    """Tracks an ongoing session along with its rolling LLM-generated conversation summary."""

    __tablename__ = "conversation_sessions"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_profile_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("user_profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )
    channel: Mapped[str] = mapped_column(String(32), default="api", index=True)
    rolling_summary: Mapped[str] = mapped_column(Text, default="")
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    last_language: Mapped[str] = mapped_column(String(16), default="ar")
    last_dialect: Mapped[str] = mapped_column(String(16), default="saudi")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    user_profile: Mapped[UserProfile | None] = relationship(back_populates="sessions")
    messages: Mapped[list["ConversationMessage"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ConversationMessage.created_at",
    )

    __table_args__ = (
        Index("ix_conv_sessions_profile_updated", "user_profile_id", "updated_at"),
        Index("ix_conv_sessions_channel_updated", "channel", "updated_at"),
    )


class ConversationMessage(Base):
    """Individual user or assistant turn persisted for paginated long-term memory and analytics."""

    __tablename__ = "conversation_messages"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    session_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("conversation_sessions.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # "user" | "assistant"
    content: Mapped[str] = mapped_column(Text)
    detected_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    detected_dialect: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rewritten_query: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    session: Mapped[ConversationSession] = relationship(back_populates="messages")

    __table_args__ = (
        Index("ix_conv_messages_session_created", "session_id", "created_at"),
        Index("ix_conv_messages_session_role", "session_id", "role"),
    )


class AuditLog(Base):
    """Compliance audit log for guardrail triggers, medical escalations, and WhatsApp events."""

    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    details: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        Index("ix_audit_logs_event_created", "event_type", "created_at"),
    )
