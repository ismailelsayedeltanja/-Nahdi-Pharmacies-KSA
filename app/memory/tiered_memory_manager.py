"""Enterprise Tiered Memory Manager: Redis L1 + PostgreSQL L2 + Rolling LLM Summarizer."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.security import normalize_phone_number
from app.db.models import AuditLog, ConversationMessage, ConversationSession, UserProfile
from app.memory.redis_client import RedisMemoryClient
from app.schemas.memory import ConversationTurnSchema, SessionMemoryResponse

logger = get_logger(__name__)

SummarizerFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]


class TieredMemoryManager:
    """Manages short-term sliding window (Redis) and long-term persistent memory (PostgreSQL).

    Features:
    - Sub-millisecond L1 context retrieval from Redis with automatic PostgreSQL fallback.
    - Persistent user dialect & language preference tracking per WhatsApp number / session.
    - Automatic rolling conversation summarization when turn count exceeds threshold.
    - Audit logging for medical safety escalations and compliance.
    """

    def __init__(self, redis_client: RedisMemoryClient) -> None:
        self._redis = redis_client
        self._settings = get_settings()

    async def load_tiered_conversation_memory(
        self,
        db: AsyncSession,
        session_id: str,
    ) -> SessionMemoryResponse:
        """Load rolling summary, user preferences, and recent sliding-window turns."""
        session_obj = await db.get(ConversationSession, session_id)
        rolling_summary = session_obj.rolling_summary if session_obj else ""
        total_turns = session_obj.turn_count if session_obj else 0
        preferred_language = session_obj.last_language if session_obj else None
        preferred_dialect = session_obj.last_dialect if session_obj else None
        user_phone: str | None = None

        if session_obj and session_obj.user_profile_id:
            profile = await db.get(UserProfile, session_obj.user_profile_id)
            if profile:
                user_phone = profile.phone_number
                preferred_language = profile.preferred_language
                preferred_dialect = profile.preferred_dialect

        # 1. Try L1 Redis cache first
        l1_turns = await self._redis.get_short_term_turns(session_id)
        if l1_turns:
            recent_turns = [ConversationTurnSchema(**t) for t in l1_turns]
        else:
            # 2. Fallback to L2 PostgreSQL and hydrate Redis
            stmt = (
                select(ConversationMessage)
                .where(ConversationMessage.session_id == session_id)
                .order_by(ConversationMessage.created_at.desc())
                .limit(self._settings.memory_short_term_window)
            )
            result = await db.execute(stmt)
            rows = list(reversed(result.scalars().all()))
            recent_turns = [
                ConversationTurnSchema(
                    role=row.role,
                    content=row.content,
                    detected_language=row.detected_language,
                    detected_dialect=row.detected_dialect,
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
        user_row = ConversationMessage(
            session_id=session_id,
            role="user",
            content=user_message,
            detected_language=detected_language,
            detected_dialect=detected_dialect,
            rewritten_query=rewritten_query,
        )
        assistant_row = ConversationMessage(
            session_id=session_id,
            role="assistant",
            content=assistant_message,
            detected_language=detected_language,
            detected_dialect=detected_dialect,
            latency_ms=latency_ms,
        )
        db.add_all([user_row, assistant_row])

        # Trigger rolling summary every N turns to preserve long-term context compactly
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
                logger.info("rolling_memory_summary_updated", session_id=session_id)
            except Exception as exc:
                logger.warning("rolling_summary_failed", session_id=session_id, error=str(exc))

        await db.commit()

        # Update Redis L1 sliding window
        window = self._settings.memory_short_term_window
        await self._redis.append_short_term_turn(
            session_id,
            {
                "role": "user",
                "content": user_message,
                "detected_language": detected_language,
                "detected_dialect": detected_dialect,
                "created_at": now.isoformat(),
            },
            window,
        )
        await self._redis.append_short_term_turn(
            session_id,
            {
                "role": "assistant",
                "content": assistant_message,
                "detected_language": detected_language,
                "detected_dialect": detected_dialect,
                "created_at": now.isoformat(),
            },
            window,
        )

    async def clear_session_memory(self, db: AsyncSession, session_id: str) -> None:
        """Delete a session's messages and summary from both PostgreSQL and Redis."""
        await db.execute(delete(ConversationSession).where(ConversationSession.id == session_id))
        await db.commit()
        await self._redis.clear_session_cache(session_id)

    async def record_audit_event(
        self, db: AsyncSession, session_id: str, channel: str, event_type: str, details: str
    ) -> None:
        """Record a compliance/safety event in PostgreSQL audit_logs."""
        db.add(
            AuditLog(
                session_id=session_id,
                channel=channel,
                event_type=event_type,
                details=details,
            )
        )
        await db.commit()
