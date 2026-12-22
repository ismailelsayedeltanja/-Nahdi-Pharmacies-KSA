"""Enterprise Tiered Memory Manager — Zero N+1 Queries (joinedload) + Server-Side Pagination."""

import math
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.security import normalize_phone_number
from app.db.models import AuditLog, ConversationMessage, ConversationSession, UserProfile
from app.memory.redis_client import RedisMemoryClient
from app.schemas.memory import (
    ConversationTurnSchema,
    PaginatedMessagesResponse,
    SessionMemoryResponse,
)

logger = get_logger(__name__)

SummarizerFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]


class TieredMemoryManager:
    """Manages short-term sliding window (Redis) and long-term persistent memory (PostgreSQL).

    Production optimizations:
    - Uses SQLAlchemy `joinedload` to fetch ConversationSession + UserProfile in ONE SQL JOIN (zero N+1).
    - Server-side paginated history queries (`LIMIT` / `OFFSET` + indexed `COUNT`) instead of SELECT *.
    - Redis L1 sliding window with automatic PostgreSQL L2 fallback.
    """

    def __init__(self, redis_client: RedisMemoryClient) -> None:
        self._redis = redis_client
        self._settings = get_settings()

    async def load_tiered_conversation_memory(
        self,
        db: AsyncSession,
        session_id: str,
    ) -> SessionMemoryResponse:
        """Load session + user profile in a single JOIN query (zero N+1) plus Redis L1 turns."""
        stmt_session = (
            select(ConversationSession)
            .options(joinedload(ConversationSession.user_profile))
            .where(ConversationSession.id == session_id)
        )
        session_obj = (await db.execute(stmt_session)).scalar_one_or_none()

        rolling_summary = session_obj.rolling_summary if session_obj else ""
        total_turns = session_obj.turn_count if session_obj else 0
        preferred_language = session_obj.last_language if session_obj else None
        preferred_dialect = session_obj.last_dialect if session_obj else None
        user_phone: str | None = None

        if session_obj and session_obj.user_profile:
            user_phone = session_obj.user_profile.phone_number
            preferred_language = session_obj.user_profile.preferred_language
            preferred_dialect = session_obj.user_profile.preferred_dialect

        # 1. L1 Redis sliding window
        l1_turns = await self._redis.get_short_term_turns(session_id)
        if l1_turns:
            recent_turns = [ConversationTurnSchema(**t) for t in l1_turns]
        else:
            # 2. Indexed L2 PostgreSQL query capped strictly to sliding window size
            stmt_msgs = (
                select(ConversationMessage)
                .where(ConversationMessage.session_id == session_id)
                .order_by(ConversationMessage.created_at.desc())
                .limit(self._settings.memory_short_term_window)
            )
            rows = list(reversed((await db.execute(stmt_msgs)).scalars().all()))
            recent_turns = [
                ConversationTurnSchema(
                    role=row.role,
                    content=row.content,
                    detected_language=row.detected_language,
                    detected_dialect=row.detected_dialect,
                    latency_ms=row.latency_ms,
                    created_at=row.created_at or datetime.now(timezone.utc),
                )
                for row in rows
            ]
            for turn in recent_turns:
                await self._redis.append_short_term_turn(
                    session_id,
                    turn.model_dump(mode="json"),
                    self._settings.memory_short_term_window,
                )

        return SessionMemoryResponse(
            session_id=session_id,
            user_phone=user_phone,
            preferred_language=preferred_language,
            preferred_dialect=preferred_dialect,
            rolling_summary=rolling_summary,
            total_turns=total_turns,
            recent_turns=recent_turns,
        )

    async def get_paginated_session_messages(
        self,
        db: AsyncSession,
        session_id: str,
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> PaginatedMessagesResponse:
        """Fetch session messages 20-by-20 using indexed LIMIT/OFFSET (never SELECT * all rows)."""
        safe_page = max(1, page)
        safe_size = max(1, min(page_size, 50))
        offset = (safe_page - 1) * safe_size

        total_stmt = select(func.count(ConversationMessage.id)).where(
            ConversationMessage.session_id == session_id
        )
        total = int((await db.execute(total_stmt)).scalar() or 0)
        total_pages = max(1, math.ceil(total / safe_size))

        rows_stmt = (
            select(ConversationMessage)
            .where(ConversationMessage.session_id == session_id)
            .order_by(ConversationMessage.created_at.desc())
            .offset(offset)
            .limit(safe_size)
        )
        rows = (await db.execute(rows_stmt)).scalars().all()

        items = [
            ConversationTurnSchema(
                role=r.role,
                content=r.content,
                detected_language=r.detected_language,
                detected_dialect=r.detected_dialect,
                latency_ms=r.latency_ms,
                created_at=r.created_at or datetime.now(timezone.utc),
            )
            for r in rows
        ]

        return PaginatedMessagesResponse(
            session_id=session_id,
            items=items,
            total=total,
            page=safe_page,
            page_size=safe_size,
            total_pages=total_pages,
            has_next=safe_page < total_pages,
            has_prev=safe_page > 1,
        )

    async def save_turn_and_update_summary(
        self,
        db: AsyncSession,
        *,
        session_id: str,
        channel: str,
        user_message: str,
        assistant_message: str,
        detected_language: str,
        detected_dialect: str,
        rewritten_query: str | None = None,
        latency_ms: float | None = None,
        user_phone: str | None = None,
        summarizer_fn: SummarizerFn | None = None,
    ) -> None:
        """Persist user & assistant turns in PostgreSQL + Redis and trigger rolling summary if due."""
        profile_id: str | None = None
        if user_phone:
            normalized = normalize_phone_number(user_phone)
            stmt = select(UserProfile).where(UserProfile.phone_number == normalized)
            profile = (await db.execute(stmt)).scalar_one_or_none()
            if profile is None:
                profile = UserProfile(
                    phone_number=normalized,
                    preferred_language=detected_language,
                    preferred_dialect=detected_dialect,
                )
                db.add(profile)
                await db.flush()
            else:
                profile.preferred_language = detected_language
                profile.preferred_dialect = detected_dialect
            profile_id = profile.id

        session_obj = await db.get(ConversationSession, session_id)
        if session_obj is None:
            session_obj = ConversationSession(
                id=session_id,
                user_profile_id=profile_id,
                channel=channel,
                turn_count=0,
                last_language=detected_language,
                last_dialect=detected_dialect,
            )
            db.add(session_obj)
            await db.flush()

        session_obj.turn_count += 2
        session_obj.last_language = detected_language
        session_obj.last_dialect = detected_dialect
        if profile_id and not session_obj.user_profile_id:
            session_obj.user_profile_id = profile_id

        now = datetime.now(timezone.utc)
        db.add_all(
            [
                ConversationMessage(
                    session_id=session_id,
                    role="user",
                    content=user_message,
                    detected_language=detected_language,
                    detected_dialect=detected_dialect,
                    rewritten_query=rewritten_query,
                ),
                ConversationMessage(
                    session_id=session_id,
                    role="assistant",
                    content=assistant_message,
                    detected_language=detected_language,
                    detected_dialect=detected_dialect,
                    latency_ms=latency_ms,
                ),
            ]
        )

        if (
            summarizer_fn is not None
            and session_obj.turn_count >= self._settings.memory_summary_trigger_turns
            and session_obj.turn_count % self._settings.memory_summary_trigger_turns == 0
        ):
            try:
                recent_l1 = await self._redis.get_short_term_turns(session_id)
                recent_pairs = [{"role": t["role"], "content": t["content"]} for t in recent_l1]
                recent_pairs.extend(
                    [
                        {"role": "user", "content": user_message},
                        {"role": "assistant", "content": assistant_message},
                    ]
                )
                session_obj.rolling_summary = await summarizer_fn(
                    session_obj.rolling_summary, recent_pairs
                )
            except Exception as exc:
                logger.warning("rolling_summary_failed", session_id=session_id, error=str(exc))

        await db.commit()

        window = self._settings.memory_short_term_window
        for role, content in (("user", user_message), ("assistant", assistant_message)):
            await self._redis.append_short_term_turn(
                session_id,
                {
                    "role": role,
                    "content": content,
                    "detected_language": detected_language,
                    "detected_dialect": detected_dialect,
                    "latency_ms": latency_ms if role == "assistant" else None,
                    "created_at": now.isoformat(),
                },
                window,
            )

    async def clear_session_memory(self, db: AsyncSession, session_id: str) -> None:
        await db.execute(delete(ConversationSession).where(ConversationSession.id == session_id))
        await db.commit()
        await self._redis.clear_session_cache(session_id)

    async def record_audit_event(
        self, db: AsyncSession, session_id: str, channel: str, event_type: str, details: str
    ) -> None:
        db.add(
            AuditLog(
                session_id=session_id,
                channel=channel,
                event_type=event_type,
                details=details,
            )
        )
        await db.commit()
