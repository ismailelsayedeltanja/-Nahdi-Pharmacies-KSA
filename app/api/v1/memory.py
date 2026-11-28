"""Tiered Memory inspection & reset endpoints."""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import ServiceContainer, get_container
from app.db.session import get_db_session
from app.schemas.memory import SessionMemoryResponse

router = APIRouter(prefix="/memory", tags=["Conversation Memory"])


@router.get("/{session_id}", response_model=SessionMemoryResponse, summary="Inspect session memory")
async def get_session_memory(
    session_id: str,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> SessionMemoryResponse:
    """Return user dialect profile, rolling summary, and recent turns for a session."""
    return await container.memory_manager.load_tiered_conversation_memory(db, session_id)


@router.delete("/{session_id}", summary="Clear session memory from Redis & PostgreSQL")
async def delete_session_memory(
    session_id: str,
    db: AsyncSession = Depends(get_db_session),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Delete all stored turns and rolling summary for the specified session."""
    await container.memory_manager.clear_session_memory(db, session_id)
    return {"status": "cleared", "session_id": session_id}
