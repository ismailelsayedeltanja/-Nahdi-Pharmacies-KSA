"""Async Redis client: L1 sliding memory, response cache, static/stats cache, rate limit & idempotency."""

import hashlib
import json
from typing import Any

from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)


class RedisMemoryClient:
    """High-speed L1 cache and short-term memory store backed by Redis."""

    def __init__(self, redis_url: str | None = None) -> None:
        settings = get_settings()
        self._redis_url = redis_url or settings.redis_url
        self._client: Redis | None = None
        self._ttl = settings.memory_ttl_seconds
        self._cache_ttl = settings.semantic_cache_ttl_seconds

    async def connect(self) -> Redis:
        if self._client is None:
            self._client = Redis.from_url(self._redis_url, decode_responses=True)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ping(self) -> bool:
        try:
            client = await self.connect()
            return bool(await client.ping())
        except Exception:
            return False

    # --- Generic Static / Reference Data TTL Cache (Eliminates repetitive DB/Qdrant hits) ---
    async def get_json_cache(self, cache_key: str) -> dict[str, Any] | list[Any] | None:
        """Retrieve a cached JSON payload by key from Redis."""
        try:
            client = await self.connect()
            raw = await client.get(f"nahdi:static:{cache_key}")
            return json.loads(raw) if raw else None
        except Exception:
            return None

    async def set_json_cache(
        self, cache_key: str, value: dict[str, Any] | list[Any], ttl_seconds: int = 60
    ) -> None:
        """Store static or slow-changing reference data in Redis with TTL."""
        try:
            client = await self.connect()
            await client.setex(
                f"nahdi:static:{cache_key}",
                ttl_seconds,
                json.dumps(value, ensure_ascii=False, default=str),
            )
        except Exception as exc:
            logger.warning("redis_set_static_cache_failed", key=cache_key, error=str(exc))

    async def invalidate_cache_key(self, cache_key: str) -> None:
        """Invalidate a cached static entry immediately upon data mutation."""
        try:
            client = await self.connect()
            await client.delete(f"nahdi:static:{cache_key}")
        except Exception:
            pass

    # --- L1 Short-Term Sliding Window ---
    async def append_short_term_turn(
        self, session_id: str, turn: dict[str, Any], window_size: int
    ) -> None:
        try:
            client = await self.connect()
            key = f"nahdi:mem:turns:{session_id}"
            await client.rpush(key, json.dumps(turn, ensure_ascii=False))
            await client.ltrim(key, -window_size, -1)
            await client.expire(key, self._ttl)
        except Exception as exc:
            logger.warning("redis_append_turn_failed", session_id=session_id, error=str(exc))

    async def get_short_term_turns(self, session_id: str) -> list[dict[str, Any]]:
        try:
            client = await self.connect()
            key = f"nahdi:mem:turns:{session_id}"
            raw_items = await client.lrange(key, 0, -1)
            return [json.loads(item) for item in raw_items]
        except Exception as exc:
            logger.warning("redis_get_turns_failed", session_id=session_id, error=str(exc))
            return []

    async def clear_session_cache(self, session_id: str) -> None:
        try:
            client = await self.connect()
            await client.delete(f"nahdi:mem:turns:{session_id}")
        except Exception as exc:
            logger.warning("redis_clear_session_failed", session_id=session_id, error=str(exc))

    # --- Exact / Normalized Response Cache ---
    @staticmethod
    def _build_cache_key(normalized_query: str, dialect: str, language: str) -> str:
        digest = hashlib.sha256(f"{language}:{dialect}:{normalized_query}".encode("utf-8")).hexdigest()
        return f"nahdi:cache:resp:{digest}"

    async def get_cached_response(
        self, normalized_query: str, dialect: str, language: str
    ) -> dict[str, Any] | None:
        try:
            client = await self.connect()
            raw = await client.get(self._build_cache_key(normalized_query, dialect, language))
            return json.loads(raw) if raw else None
        except Exception:
            return None

    async def set_cached_response(
        self, normalized_query: str, dialect: str, language: str, payload: dict[str, Any]
    ) -> None:
        try:
            client = await self.connect()
            await client.setex(
                self._build_cache_key(normalized_query, dialect, language),
                self._cache_ttl,
                json.dumps(payload, ensure_ascii=False, default=str),
            )
        except Exception as exc:
            logger.warning("redis_set_cache_failed", error=str(exc))

    # --- Webhook Idempotency & Rate Limiting ---
    async def mark_webhook_message_processed(self, message_id: str, ttl_seconds: int = 3600) -> bool:
        try:
            client = await self.connect()
            key = f"nahdi:wa:dedup:{message_id}"
            was_set = await client.set(key, "1", ex=ttl_seconds, nx=True)
            return bool(was_set)
        except Exception as exc:
            logger.warning("redis_dedup_failed", message_id=message_id, error=str(exc))
            return True

    async def check_rate_limit(self, identifier: str, max_requests: int, window_seconds: int = 60) -> bool:
        try:
            client = await self.connect()
            key = f"nahdi:ratelimit:{identifier}"
            current = await client.incr(key)
            if current == 1:
                await client.expire(key, window_seconds)
            return current <= max_requests
        except Exception:
            return True
