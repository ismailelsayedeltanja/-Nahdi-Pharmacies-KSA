"""Typed domain exceptions and centralized FastAPI error handlers."""

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse


class NahdiRAGError(Exception):
    """Base exception for the Nahdi Advanced RAG platform."""

    def __init__(self, message: str, status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class RateLimitExceededError(NahdiRAGError):
    """Raised when a user or session exceeds the configured rate limit."""

    def __init__(self, message: str = "Rate limit exceeded. Please try again shortly."):
        super().__init__(message, status_code=status.HTTP_429_TOO_MANY_REQUESTS)


class VectorStoreError(NahdiRAGError):
    """Raised when Qdrant vector operations fail."""

    def __init__(self, message: str):
        super().__init__(message, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


class LLMGenerationError(NahdiRAGError):
    """Raised when Groq LLM inference fails after retries."""

    def __init__(self, message: str):
        super().__init__(message, status_code=status.HTTP_502_BAD_GATEWAY)


class WhatsAppDeliveryError(NahdiRAGError):
    """Raised when sending an outbound WhatsApp message fails."""

    def __init__(self, message: str):
        super().__init__(message, status_code=status.HTTP_502_BAD_GATEWAY)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach structured JSON exception handlers to the FastAPI application."""

    @app.exception_handler(NahdiRAGError)
    async def handle_domain_error(_request: Request, exc: NahdiRAGError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.__class__.__name__, "detail": exc.message},
        )
