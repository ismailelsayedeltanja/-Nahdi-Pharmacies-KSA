"""Aggregates all API v1 routers."""

from fastapi import APIRouter

from app.api.v1 import chat, health, ingest, memory, whatsapp

api_v1_router = APIRouter()
api_v1_router.include_router(health.router)
api_v1_router.include_router(chat.router)
api_v1_router.include_router(ingest.router)
api_v1_router.include_router(memory.router)
api_v1_router.include_router(whatsapp.router)
