"""Chat & Streaming RAG endpoints."""

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import ServiceContainer, get_container
from app.db.session import get_db_session
from app.schemas.chat import ChatRequest, ChatResponse

router = APIRouter(prefix="/chat", tags=["Chat & RAG"])


@router.post("", response_model=ChatResponse, summary="Ask Nahdi AI Assistant (Advanced RAG)")
async def chat_with_nahdi_assistant(
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> ChatResponse:
    """Process a user query through the full Advanced RAG + Dialect + Memory pipeline."""
    return await container.rag_pipeline.process_chat_request(db=db, request=payload)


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
