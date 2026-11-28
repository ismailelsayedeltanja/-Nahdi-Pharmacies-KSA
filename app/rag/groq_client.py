"""Async Groq LLM client with exponential backoff retries, JSON mode, and streaming."""

from collections.abc import AsyncGenerator

from groq import AsyncGroq
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.config import get_settings
from app.core.exceptions import LLMGenerationError
from app.core.logging import get_logger

logger = get_logger(__name__)


class GroqLLMClient:
    """Production wrapper around Groq's ultra-low-latency LPU inference API."""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._client = AsyncGroq(
            api_key=self._settings.groq_api_key or "missing-groq-api-key",
            timeout=float(self._settings.groq_timeout_seconds),
        )

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=0.5, min=0.5, max=4.0),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    )
    async def generate_chat_completion(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        json_mode: bool = False,
    ) -> str:
        """Execute a resilient non-streaming chat completion request on Groq."""
        chosen_model = model or self._settings.groq_primary_model
        try:
            kwargs: dict = {
                "model": chosen_model,
                "messages": messages,
                "temperature": self._settings.groq_temperature
                if temperature is None
                else temperature,
                "max_tokens": max_tokens or self._settings.groq_max_tokens,
            }
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}

            response = await self._client.chat.completions.create(**kwargs)
            content = response.choices[0].message.content or ""
            return content.strip()
        except Exception as exc:
            logger.error("groq_completion_failed", model=chosen_model, error=str(exc))
            raise LLMGenerationError(f"Groq inference failed: {exc}") from exc

    async def stream_chat_completion(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str, None]:
        """Stream tokens incrementally from Groq for real-time SSE responses."""
        chosen_model = model or self._settings.groq_primary_model
        try:
            stream = await self._client.chat.completions.create(
                model=chosen_model,
                messages=messages,
                temperature=self._settings.groq_temperature
                if temperature is None
                else temperature,
                max_tokens=max_tokens or self._settings.groq_max_tokens,
                stream=True,
            )
            async for chunk in stream:
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as exc:
            logger.error("groq_stream_failed", model=chosen_model, error=str(exc))
            raise LLMGenerationError(f"Groq streaming failed: {exc}") from exc

    async def summarize_conversation_history(
        self,
        existing_summary: str,
        recent_turns: list[dict[str, str]],
    ) -> str:
        """Compress older turns into a concise rolling summary using the fast Groq model."""
        turns_text = "\n".join(f"{t['role']}: {t['content']}" for t in recent_turns)
        prompt = (
            "Update the concise rolling memory summary for a Nahdi Pharmacies customer conversation. "
            "Preserve user needs, mentioned products/categories, city/branch preferences, and any "
            "stated allergies or constraints. Keep it under 120 words.\n\n"
            f"Previous summary:\n{existing_summary or 'None'}\n\n"
            f"Recent turns:\n{turns_text}"
        )
        return await self.generate_chat_completion(
            messages=[
                {"role": "system", "content": "You produce concise, factual conversation memory summaries."},
                {"role": "user", "content": prompt},
            ],
            model=self._settings.groq_fast_model,
            temperature=0.1,
            max_tokens=220,
        )
