# بيستقبل الرساله من واتساب او ستريملايت الي انا عملتها
from dataclasses import dataclass

from fastapi import Request

from app.integrations.whatsapp.service import WhatsAppWebhookService
from app.memory.redis_client import RedisMemoryClient
from app.memory.tiered_memory_manager import TieredMemoryManager
from app.rag.embeddings import HybridEmbeddingService
from app.rag.groq_client import GroqLLMClient
from app.rag.pipeline import AdvancedRAGPipeline
from app.rag.qdrant_store import QdrantHybridStore
from app.rag.reranker import DocumentReranker


@dataclass
class ServiceContainer:
    """Holds initialized singleton services attached to FastAPI app.state."""

    redis_client: RedisMemoryClient
    memory_manager: TieredMemoryManager
    embedding_service: HybridEmbeddingService
    qdrant_store: QdrantHybridStore
    groq_client: GroqLLMClient
    reranker: DocumentReranker
    rag_pipeline: AdvancedRAGPipeline
    whatsapp_service: WhatsAppWebhookService


def build_service_container() -> ServiceContainer:
    """Wire up all application dependencies cleanly."""
    redis_client = RedisMemoryClient()
    memory_manager = TieredMemoryManager(redis_client=redis_client)
    embedding_service = HybridEmbeddingService()
    qdrant_store = QdrantHybridStore(embedding_service=embedding_service)
    groq_client = GroqLLMClient()
    reranker = DocumentReranker()
    rag_pipeline = AdvancedRAGPipeline(
        qdrant_store=qdrant_store,
        groq_client=groq_client,
        reranker=reranker,
        memory_manager=memory_manager,
        redis_client=redis_client,
    )
    whatsapp_service = WhatsAppWebhookService(
        rag_pipeline=rag_pipeline,
        redis_client=redis_client,
    )
    return ServiceContainer(
        redis_client=redis_client,
        memory_manager=memory_manager,
        embedding_service=embedding_service,
        qdrant_store=qdrant_store,
        groq_client=groq_client,
        reranker=reranker,
        rag_pipeline=rag_pipeline,
        whatsapp_service=whatsapp_service,
    )


def get_container(request: Request) -> ServiceContainer:
    """FastAPI dependency returning the ServiceContainer from app.state."""
    return request.app.state.container  # type: ignore[no-any-return]
