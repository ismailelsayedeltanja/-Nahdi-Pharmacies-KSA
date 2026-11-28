"""Pydantic v2 schemas for document ingestion and Qdrant collection management."""

from typing import Any

from pydantic import BaseModel, Field


class IngestTextRequest(BaseModel):
    """Request payload for indexing raw text into Qdrant."""

    title: str = Field(..., min_length=2, max_length=256)
    content: str = Field(..., min_length=10)
    category: str = Field(default="general", description="e.g. branches, otc, skincare, nuhdeek, delivery, policy")
    language: str = Field(default="ar", description="ar, en, or bilingual")
    metadata: dict[str, Any] = Field(default_factory=dict)


class IngestResponse(BaseModel):
    """Result summary after chunking, embedding, and upserting into Qdrant."""

    status: str = "indexed"
    collection_name: str
    documents_processed: int
    chunks_indexed: int


class CollectionStatsResponse(BaseModel):
    """Live Qdrant collection statistics."""

    collection_name: str
    points_count: int
    vectors_count: int
    status: str
