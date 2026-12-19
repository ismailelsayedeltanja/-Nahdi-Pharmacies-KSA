"""Tiered Memory inspection, server-side pagination, and reset endpoints."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import ServiceContainer, get_container
from app.db.session import get_db_session
from app.schemas.memory import PaginatedMessagesResponse, SessionMemoryResponse

router = APIRouter(prefix="/memory", tags=["Conversation Memory"])


@router.get("/{session_id}", response_model=SessionMemoryResponse, summary="Inspect session memory")
async def get_session_memory(
    session_id: str,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> SessionMemoryResponse:
    """Return user dialect profile, rolling summary, and recent L1 turns in one JOIN query."""
    return await container.memory_manager.load_tiered_conversation_memory(db, session_id)


@router.get(
    "/{session_id}/messages",
    response_model=PaginatedMessagesResponse,
    summary="Paginated conversation history (20 items per page; never SELECT * all rows)",
)
async def list_paginated_session_messages(
    session_id: str,
    page: int = Query(default=1, ge=1, description="1-based page number"),
    page_size: int = Query(default=20, ge=1, le=50, description="Items per page (max 50)"),
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> PaginatedMessagesResponse:
    """Return indexed server-side paginated messages for high-scale production UIs."""
    return await container.memory_manager.get_paginated_session_messages(
        db=db,
        session_id=session_id,
        page=page,
        page_size=page_size,
    )


@router.delete("/{session_id}", summary="Clear session memory from Redis & PostgreSQL")
async def delete_session_memory(
    session_id: str,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Delete all stored turns and rolling summary for the specified session."""
    await container.memory_manager.clear_session_memory(db, session_id)
    return {"status": "cleared", "session_id": session_id}
