"""Enterprise-Grade Async Groq LLM Client for Production RAG Workloads.

Production engineering patterns implemented:
1. Selective Transient Retries with Jitter: Retries ONLY transient network/429/5xx errors
   using random exponential backoff (never wastes latency retrying 400/401/404 client errors).
2. Automatic Model Fallback Cascade: Falls back from primary model to fast model on outage,
   429 exhaustion, or model unavailability so customer traffic stays live.
3. Lightweight Circuit Breaker: Opens after consecutive upstream failures to protect FastAPI
   workers from cascading timeouts, then probes recovery in Half-Open state.
4. Async Concurrency Limiter (Semaphore): Prevents burst traffic from triggering 429 storms.
5. Token Usage & Latency Telemetry: Logs prompt_tokens, completion_tokens, total_tokens,
   and latency_ms on every call via structlog.
6. Output Hygiene: Automatically strips reasoning tags (<think>...</think>), accidental HTML
   tags, emojis (in customer text mode), and markdown fences in JSON mode.
7. Multimodal-ready message typing (supports both text and Vision payloads) + clean shutdown.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncGenerator
from typing import Any

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncGroq,
    InternalServerError,
    RateLimitError,
)
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import get_settings
from app.core.exceptions import LLMGenerationError
from app.core.logging import get_logger

logger = get_logger(__name__)

# Only retry truly transient upstream failures (never 400/401/403/404)
TRANSIENT_GROQ_ERRORS = (
    RateLimitError,
    APITimeoutError,
    APIConnectionError,
    InternalServerError,
)

THINK_TAG_PATTERN = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
JSON_FENCE_PATTERN = re.compile(r"^```(?:json)?\s*|\s*```$", flags=re.IGNORECASE)
EMOJI_PATTERN = re.compile(
    "["
    "\U0001F300-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"
    "]+"
)


class _CircuitBreaker:
    """Thread-safe / async-safe lightweight circuit breaker for upstream LLM resilience."""

    def __init__(self, failure_threshold: int = 5, recovery_timeout_seconds: float = 30.0) -> None:
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout_seconds
        self._consecutive_failures = 0
        self._opened_at: float | None = None

    def allow_request(self) -> bool:
        """Return True if Closed or Half-Open (cooldown elapsed); False if Open."""
        if self._opened_at is None:
            return True
        if (time.monotonic() - self._opened_at) >= self._recovery_timeout:
            return True  # Half-open probe
        return False

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self._failure_threshold and self._opened_at is None:
            self._opened_at = time.monotonic()
            logger.error(
                "groq_circuit_breaker_opened",
                consecutive_failures=self._consecutive_failures,
                cooldown_seconds=self._recovery_timeout,
            )


def _clean_model_output(raw_text: str, *, json_mode: bool = False, strip_formatting: bool = True) -> str:
    """Remove leaked reasoning blocks, accidental HTML/emojis, or JSON code fences."""
    cleaned = THINK_TAG_PATTERN.sub("", raw_text).strip()
    if json_mode:
        cleaned = JSON_FENCE_PATTERN.sub("", cleaned).strip()
        return cleaned
    if strip_formatting:
        cleaned = HTML_TAG_PATTERN.sub("", cleaned)
        cleaned = EMOJI_PATTERN.sub("", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class GroqLLMClient:
    """Production-hardened async wrapper around Groq's LPU inference API."""

    def __init__(
        self,
        *,
        max_concurrent_requests: int = 20,
        circuit_failure_threshold: int = 5,
        circuit_recovery_seconds: float = 30.0,
    ) -> None:
        self._settings = get_settings()
        self._client = AsyncGroq(
            api_key=self._settings.groq_api_key or "missing-groq-api-key",
            timeout=float(self._settings.groq_timeout_seconds),
            max_retries=0,  # Managed explicitly by Tenacity + fallback cascade below
        )
        self._semaphore = asyncio.Semaphore(max_concurrent_requests)
        self._breaker = _CircuitBreaker(
            failure_threshold=circuit_failure_threshold,
            recovery_timeout_seconds=circuit_recovery_seconds,
        )

    def _build_model_cascade(self, requested_model: str | None) -> list[str]:
        """Return deduplicated [primary, fallback] model list."""
        primary = requested_model or self._settings.groq_primary_model
        fallback = self._settings.groq_fast_model
        models = [primary]
        if fallback and fallback != primary:
            models.append(fallback)
        return models

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_random_exponential(multiplier=0.4, max=4.0),
        retry=retry_if_exception_type(TRANSIENT_GROQ_ERRORS),
        reraise=True,
    )
    async def _invoke_completion_with_retry(self, kwargs: dict[str, Any]) -> Any:
        """Execute a single Groq completion call with jittered retries on transient errors only."""
        async with self._semaphore:
            return await self._client.chat.completions.create(**kwargs)

    async def generate_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
        sanitize_output: bool = True,
    ) -> str:
        """Execute a resilient chat completion with circuit breaker, retries, and model fallback."""
        if not self._breaker.allow_request():
            raise LLMGenerationError(
                "Groq service is temporarily paused by circuit breaker due to upstream failures."
            )

        resolved_temp = self._settings.groq_temperature if temperature is None else temperature
        resolved_max_tokens = max_tokens or self._settings.groq_max_tokens
        last_error: Exception | None = None

        for candidate_model in self._build_model_cascade(model):
            t0 = time.perf_counter()
            kwargs: dict[str, Any] = {
                "model": candidate_model,
                "messages": messages,
                "temperature": resolved_temp,
                "max_tokens": resolved_max_tokens,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}

            try:
                response = await self._invoke_completion_with_retry(kwargs)
                raw_content = response.choices[0].message.content or ""
                cleaned = _clean_model_output(
                    raw_content,
                    json_mode=json_mode,
                    strip_formatting=sanitize_output,
                )

                if json_mode:
                    # Validate JSON integrity before returning to callers like query_transformer
                    json.loads(cleaned)

                usage = getattr(response, "usage", None)
                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                self._breaker.record_success()

                logger.info(
                    "groq_completion_succeeded",
                    model=candidate_model,
                    latency_ms=latency_ms,
                    prompt_tokens=getattr(usage, "prompt_tokens", None),
                    completion_tokens=getattr(usage, "completion_tokens", None),
                    total_tokens=getattr(usage, "total_tokens", None),
                    json_mode=json_mode,
                )
                return cleaned

            except APIStatusError as exc:
                last_error = exc
                logger.warning(
                    "groq_model_attempt_failed",
                    model=candidate_model,
                    status_code=getattr(exc, "status_code", None),
                    error=str(exc),
                )
                # Do not fail over on 401 Unauthorized (invalid API key affects all models)
                if getattr(exc, "status_code", None) == 401:
                    break
                continue
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "groq_model_attempt_error",
                    model=candidate_model,
                    error=str(exc),
                )
                continue

        self._breaker.record_failure()
        logger.error("groq_all_models_failed", error=str(last_error))
        raise LLMGenerationError(f"Groq inference failed across fallback chain: {last_error}") from last_error

    async def stream_chat_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """Stream tokens incrementally with automatic model fallback before first token is emitted."""
        if not self._breaker.allow_request():
            raise LLMGenerationError(
                "Groq streaming is temporarily paused by circuit breaker due to upstream failures."
            )

        resolved_temp = self._settings.groq_temperature if temperature is None else temperature
        resolved_max_tokens = max_tokens or self._settings.groq_max_tokens
        last_error: Exception | None = None

        for candidate_model in self._build_model_cascade(model):
            t0 = time.perf_counter()
            emitted_any = False
            try:
                async with self._semaphore:
                    stream = await self._client.chat.completions.create(
                        model=candidate_model,
                        messages=messages,  # type: ignore[arg-type]
                        temperature=resolved_temp,
                        max_tokens=resolved_max_tokens,
                        stream=True,
                    )
                    async for chunk in stream:  # type: ignore[union-attr]
                        delta = chunk.choices[0].delta.content
                        if delta:
                            emitted_any = True
                            yield delta

                self._breaker.record_success()
                logger.info(
                    "groq_stream_completed",
                    model=candidate_model,
                    latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                return
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "groq_stream_attempt_failed",
                    model=candidate_model,
                    emitted_any=emitted_any,
                    error=str(exc),
                )
                # Once partial tokens have already reached the client, cannot transparently retry
                if emitted_any:
                    break

        self._breaker.record_failure()
        raise LLMGenerationError(f"Groq streaming failed: {last_error}") from last_error

    async def summarize_conversation_history(
        self,
        existing_summary: str,
        recent_turns: list[dict[str, str]],
    ) -> str:
        """Compress older turns into a factual rolling summary using the fast Groq model."""
        turns_text = "\n".join(f"{t['role']}: {t['content']}" for t in recent_turns)
        prompt = (
            "Update the concise rolling memory summary for a Nahdi Pharmacies customer conversation. "
            "Preserve customer intent, mentioned products or categories, city/branch preferences, "
            "preferred language/dialect, and any stated allergies or constraints. "
            "Do NOT invent facts. Keep under 120 words in plain text.\n\n"
            f"Previous summary:\n{existing_summary or 'None'}\n\n"
            f"Recent turns:\n{turns_text}"
        )
        return await self.generate_chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": "You produce concise, strictly factual customer memory summaries in plain text.",
                },
                {"role": "user", "content": prompt},
            ],
            model=self._settings.groq_fast_model,
            temperature=0.1,
            max_tokens=220,
        )

    async def close(self) -> None:
        """Gracefully close underlying HTTP connection pool on FastAPI shutdown."""
        try:
            await self._client.close()
        except Exception:
            pass