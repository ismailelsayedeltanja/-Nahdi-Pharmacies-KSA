"""
==============================================================================
الصورة الكبيرة في سطر واحد:
ملف `app/api/v1/chat.py` ده هو "شباك الاستقبال الرئيسي لأسئلة العملاء" —
يدعم 3 مسارات إنتاجية:
1) `POST /api/v1/chat`: خط الـ RAG الكامل (فهم اللهجة + البحث الهجين في Qdrant +
   إعادة الترتيب + ذاكرة Redis/PostgreSQL + Groq).
2) `POST /api/v1/chat/vision`: استقبال صورة عبوة دواء بحد أقصى `IMAGE_MAX_UPLOAD_MB`،
   ضغطها إلى WebP خارج الـ Event Loop، قراءة العبوة عبر Groq Vision، ثم توثيق
   الإجابة عبر محرك الـ RAG وضوابط السلامة الدوائية.
3) `POST /api/v1/chat/stream`: بث الإجابة لحظياً عبر Server-Sent Events (SSE)
   مع فحص انقطاع العميل ومنع حقن إطارات SSE.
==============================================================================
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.core.exceptions import NahdiRAGError
from app.core.logging import get_logger
from app.db.session import get_db_session
from app.rag.vision_service import (
    extract_medication_details_from_image,
    optimize_medication_image_async,
)
from app.schemas.chat import ArabicDialect, ChatRequest, ChatResponse

logger = get_logger(__name__)
router = APIRouter(prefix="/chat", tags=["Chat & Vision RAG"])

_CHAT_TIMEOUT_SECONDS = 90.0
_STREAM_TIMEOUT_SECONDS = 120.0
_UPLOAD_CHUNK_SIZE = 256 * 1024
_MAX_CHAT_MESSAGE_CHARS = 4000
_DEFAULT_VISION_QUESTION = "ما هو هذا الدواء وما استخدامه وطريقة حفظه؟"
_SSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store, no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _format_sse_data(token: str) -> str:
    """Encode a text chunk as a valid SSE data frame preserving newlines safely."""
    normalized = token.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    return "".join(f"data: {line}\n" for line in lines) + "\n"


def _format_sse_error(error_name: str, detail: str, request_id: str | None) -> str:
    """Build a structured SSE error event matching the platform's JSON error schema."""
    body: dict[str, str] = {"error": error_name, "detail": detail}
    if request_id:
        body["request_id"] = request_id
    return f"event: error\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"


async def _safe_rollback(db: AsyncSession, bound_logger: structlog.stdlib.BoundLogger) -> None:
    """Roll back any open database transaction without masking the original error."""
    try:
        await db.rollback()
    except Exception as exc:
        bound_logger.warning("chat_stream_db_rollback_failed", error=str(exc))


async def _read_bounded_image(upload: UploadFile, max_bytes: int, max_mb: int) -> bytes:
    """Read an uploaded image in bounded chunks so oversized payloads fail with 413 before OOM."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(_UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Image exceeds maximum allowed size of {max_mb} MB.",
            )
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded image is empty.")
    return raw


@router.post("", response_model=ChatResponse, summary="Ask Nahdi AI Assistant (Advanced RAG)")
async def chat_with_nahdi_assistant(
    payload: ChatRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> ChatResponse:
    """Process a user query through the full Advanced RAG + Dialect + Memory pipeline."""
    started_at = time.perf_counter()
    session_id = getattr(payload, "session_id", None)
    channel = getattr(payload, "channel", "api")
    try:
        result = await asyncio.wait_for(
            container.rag_pipeline.process_chat_request(db=db, request=payload),
            timeout=_CHAT_TIMEOUT_SECONDS,
        )
    except TimeoutError as exc:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
        logger.error("chat_request_timeout", session_id=session_id, channel=channel, latency_ms=elapsed_ms)
        raise NahdiRAGError(
            "The assistant took too long to respond. Please try again shortly.",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            internal_detail=f"process_chat_request exceeded {_CHAT_TIMEOUT_SECONDS}s",
        ) from exc

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
    logger.info("chat_request_completed", session_id=session_id, channel=channel, latency_ms=elapsed_ms)
    return result


@router.post("/vision", summary="Ask about a medication or product by uploading its photo")
async def chat_with_medication_image(
    image: Annotated[UploadFile, File(description="Photo of the medication box, bottle, or label")],
    session_id: Annotated[str, Form()],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    container: Annotated[ServiceContainer, Depends(get_container)],
    message: Annotated[str, Form()] = _DEFAULT_VISION_QUESTION,
    channel: Annotated[str, Form()] = "streamlit",
    user_phone: Annotated[str | None, Form()] = None,
    category_filter: Annotated[str | None, Form()] = None,
    force_dialect: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    """Optimize photo to lightweight WebP, read packaging via Groq Vision, and ground via RAG."""
    started_at = time.perf_counter()
    settings = get_settings()
    max_bytes = settings.image_max_upload_mb * 1024 * 1024

    try:
        raw_bytes = await _read_bounded_image(image, max_bytes, settings.image_max_upload_mb)
    finally:
        await image.close()

    try:
        optimized = await optimize_medication_image_async(raw_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    clean_message = message.strip() or _DEFAULT_VISION_QUESTION
    clean_channel = channel.strip() or "streamlit"
    clean_phone = (user_phone or "").strip() or None
    clean_category = (category_filter or "").strip() or None
    raw_dialect = (force_dialect or "").strip()
    valid_dialects = {d.value for d in ArabicDialect}
    parsed_dialect: ArabicDialect | None = (
        ArabicDialect(raw_dialect) if raw_dialect in valid_dialects else None
    )

    async def _run_vision_and_rag() -> tuple[str, ChatResponse]:
        extracted = await extract_medication_details_from_image(
            groq_client=container.groq_client,
            optimized_image=optimized,
            user_question=clean_message,
        )
        header = "\n\n[تفاصيل عبوة الدواء المقروءة من الصورة المرفقة]\n"
        available = _MAX_CHAT_MESSAGE_CHARS - len(clean_message) - len(header)
        enriched_message = (
            f"{clean_message}{header}{extracted[:available]}"
            if available > 50
            else clean_message[:_MAX_CHAT_MESSAGE_CHARS]
        )
        try:
            chat_req = ChatRequest.model_validate(
                {
                    "session_id": session_id,
                    "message": enriched_message,
                    "channel": clean_channel,
                    "user_phone": clean_phone,
                    "category_filter": clean_category,
                    "force_dialect": parsed_dialect,
                }
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=422,
                detail=exc.errors(include_url=False),
            ) from exc

        response = await container.rag_pipeline.process_chat_request(db=db, request=chat_req)
        return extracted, response

    try:
        extracted_label, rag_response = await asyncio.wait_for(
            _run_vision_and_rag(), timeout=_CHAT_TIMEOUT_SECONDS
        )
    except TimeoutError as exc:
        elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
        logger.error("chat_vision_timeout", session_id=session_id, channel=clean_channel, latency_ms=elapsed_ms)
        raise NahdiRAGError(
            "Image analysis took too long to respond. Please try again shortly.",
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            internal_detail=f"chat_with_medication_image exceeded {_CHAT_TIMEOUT_SECONDS}s",
        ) from exc

    elapsed_ms = round((time.perf_counter() - started_at) * 1000, 1)
    logger.info(
        "chat_vision_completed",
        session_id=session_id,
        channel=clean_channel,
        latency_ms=elapsed_ms,
        compressed_kb=round(optimized.compressed_bytes_size / 1024, 1),
    )

    return {
        **rag_response.model_dump(mode="json"),
        "vision_extracted_label": extracted_label,
        "image_optimization": {
            "format": "webp",
            "original_kb": round(optimized.original_bytes_size / 1024, 1),
            "compressed_kb": round(optimized.compressed_bytes_size / 1024, 1),
            "saved_pct": optimized.compression_ratio_pct,
            "dimensions": f"{optimized.width}x{optimized.height}",
            "thumbnail_data_uri": optimized.data_uri,
        },
    }


@router.post("/stream", summary="Stream Nahdi AI Assistant response via Server-Sent Events")
async def stream_nahdi_assistant(
    request: Request,
    payload: ChatRequest,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    container: Annotated[ServiceContainer, Depends(get_container)],
) -> StreamingResponse:
    """Stream grounded RAG tokens in real time with disconnect detection and error framing."""
    raw_request_id = structlog.contextvars.get_contextvars().get("request_id")
    request_id = str(raw_request_id) if raw_request_id else None
    session_id = getattr(payload, "session_id", None)
    channel = getattr(payload, "channel", "api")
    bound_logger = logger.bind(request_id=request_id, session_id=session_id, channel=channel)

    async def event_generator() -> AsyncGenerator[str, None]:
        started_at = time.perf_counter()
        chunks_sent = 0
        try:
            async with asyncio.timeout(_STREAM_TIMEOUT_SECONDS):
                async for token in container.rag_pipeline.stream_chat_request(db=db, request=payload):
                    if await request.is_disconnected():
                        bound_logger.info(
                            "chat_stream_client_disconnected",
                            chunks_sent=chunks_sent,
                            latency_ms=round((time.perf_counter() - started_at) * 1000, 1),
                        )
                        await _safe_rollback(db, bound_logger)
                        return
                    if not token:
                        continue
                    chunks_sent += 1
                    yield _format_sse_data(token)
            yield "data: [DONE]\n\n"
            bound_logger.info(
                "chat_stream_completed",
                chunks_sent=chunks_sent,
                latency_ms=round((time.perf_counter() - started_at) * 1000, 1),
            )
        except asyncio.CancelledError:
            bound_logger.info("chat_stream_cancelled", chunks_sent=chunks_sent)
            await _safe_rollback(db, bound_logger)
            raise
        except TimeoutError:
            bound_logger.error(
                "chat_stream_timeout",
                chunks_sent=chunks_sent,
                timeout_seconds=_STREAM_TIMEOUT_SECONDS,
            )
            await _safe_rollback(db, bound_logger)
            yield _format_sse_error(
                "StreamTimeoutError",
                "The response stream timed out. Please try again.",
                request_id,
            )
        except NahdiRAGError as exc:
            log_method = bound_logger.error if exc.status_code >= 500 else bound_logger.warning
            log_method(
                "chat_stream_domain_error",
                error_type=exc.__class__.__name__,
                status_code=exc.status_code,
                detail=exc.message,
                internal_detail=exc.internal_detail,
                chunks_sent=chunks_sent,
            )
            await _safe_rollback(db, bound_logger)
            yield _format_sse_error(exc.__class__.__name__, exc.message, request_id)
        except Exception as exc:
            bound_logger.exception(
                "chat_stream_unexpected_error",
                error_type=exc.__class__.__name__,
                chunks_sent=chunks_sent,
            )
            await _safe_rollback(db, bound_logger)
            yield _format_sse_error(
                "InternalServerError",
                "An unexpected error occurred while streaming the response.",
                request_id,
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )
