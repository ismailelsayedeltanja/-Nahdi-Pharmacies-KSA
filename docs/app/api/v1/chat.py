"""Chat, Streaming, and Multimodal Medication Photo Vision RAG endpoints."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.db.session import get_db_session
from app.rag.vision_service import (
    extract_medication_details_from_image,
    optimize_medication_image,
)
from app.schemas.chat import ArabicDialect, ChatRequest, ChatResponse

router = APIRouter(prefix="/chat", tags=["Chat & Vision RAG"])


@router.post("", response_model=ChatResponse, summary="Ask Nahdi AI Assistant (Advanced RAG)")
async def chat_with_nahdi_assistant(
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> ChatResponse:
    """Process a text query through the full Advanced RAG + Dialect + Memory pipeline."""
    return await container.rag_pipeline.process_chat_request(db=db, request=payload)


@router.post("/vision", summary="Ask about a medication or product by uploading its photo")
async def chat_with_medication_image(
    image: UploadFile = File(..., description="Photo of the medication box, bottle, or prescription label"),
    message: str = Form(default="ما هو هذا الدواء وما استخدامه وطريقة حفظه؟"),
    session_id: str = Form(...),
    channel: str = Form(default="streamlit"),
    user_phone: str | None = Form(default=None),
    category_filter: str | None = Form(default=None),
    force_dialect: str | None = Form(default=None),
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Optimize photo to lightweight WebP, read label via Groq Vision, and ground via Advanced RAG."""
    settings = get_settings()
    raw_bytes = await image.read()
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded image is empty.")

    max_bytes = settings.image_max_upload_mb * 1024 * 1024
    if len(raw_bytes) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Image exceeds maximum allowed size of {settings.image_max_upload_mb} MB.",
        )

    # 1. Compress & resize image into lightweight WebP (e.g., 8MB JPEG -> ~70KB WebP)
    try:
        optimized = optimize_medication_image(raw_bytes)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or unsupported image file: {exc}",
        ) from exc

    # 2. Extract printed medication name, active ingredient & dosage form via Groq Vision
    extracted_label = await extract_medication_details_from_image(
        groq_client=container.groq_client,
        optimized_image=optimized,
        user_question=message,
    )

    # 3. Route combined query through the full Advanced RAG pipeline (Qdrant + Guardrails + Dialect + Memory)
    enriched_message = (
        f"{message}\n\n"
        f"[تفاصيل عبوة الدواء المقروءة من الصورة المرفقة]\n{extracted_label}"
    )
    parsed_dialect = (
        ArabicDialect(force_dialect)
        if force_dialect and force_dialect in {d.value for d in ArabicDialect}
        else None
    )

    rag_response = await container.rag_pipeline.process_chat_request(
        db=db,
        request=ChatRequest(
            session_id=session_id,
            message=enriched_message,
            channel=channel,
            user_phone=user_phone,
            category_filter=category_filter,
            force_dialect=parsed_dialect,
        ),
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
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> StreamingResponse:
    """Stream grounded RAG tokens in real time."""

    async def event_generator():
        async for token in container.rag_pipeline.stream_chat_request(db=db, request=payload):
            yield f"data: {token}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
