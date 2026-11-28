"""WhatsApp Webhook Orchestration Service with Idempotency & Async RAG Dispatch."""

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.metrics import WHATSAPP_MESSAGES_TOTAL
from app.core.security import normalize_phone_number
from app.db.session import get_session_factory
from app.integrations.whatsapp.base import WhatsAppProvider
from app.integrations.whatsapp.meta_cloud import MetaWhatsAppCloudProvider
from app.integrations.whatsapp.twilio_provider import TwilioWhatsAppProvider
from app.memory.redis_client import RedisMemoryClient
from app.rag.pipeline import AdvancedRAGPipeline
from app.schemas.chat import ChatRequest
from app.schemas.whatsapp import MetaWebhookPayload, WhatsAppInboundMessage

logger = get_logger(__name__)


def build_whatsapp_provider() -> WhatsAppProvider:
    """Factory returning the configured WhatsApp provider (Meta Cloud API or Twilio)."""
    settings = get_settings()
    if settings.whatsapp_provider == "twilio":
        return TwilioWhatsAppProvider()
    return MetaWhatsAppCloudProvider()


class WhatsAppWebhookService:
    """Parses Meta/Twilio webhooks, deduplicates retries, invokes AdvancedRAGPipeline, and replies."""

    def __init__(
        self,
        *,
        rag_pipeline: AdvancedRAGPipeline,
        redis_client: RedisMemoryClient,
        provider: WhatsAppProvider | None = None,
    ) -> None:
        self._pipeline = rag_pipeline
        self._redis = redis_client
        self._provider = provider or build_whatsapp_provider()
        self._settings = get_settings()

    @staticmethod
    def extract_messages_from_meta_payload(
        payload: MetaWebhookPayload,
    ) -> list[WhatsAppInboundMessage]:
        """Extract normalized inbound text messages from a Meta Cloud API webhook payload."""
        inbound: list[WhatsAppInboundMessage] = []
        for entry in payload.entry:
            for change in entry.get("changes", []):
                value = change.get("value", {})
                contacts = value.get("contacts", [])
                sender_name = (
                    contacts[0].get("profile", {}).get("name")
                    if contacts and isinstance(contacts[0], dict)
                    else None
                )
                for msg in value.get("messages", []):
                    if msg.get("type") == "text":
                        text_body = msg.get("text", {}).get("body", "").strip()
                        if text_body:
                            inbound.append(
                                WhatsAppInboundMessage(
                                    message_id=str(msg.get("id", "")),
                                    from_number=str(msg.get("from", "")),
                                    sender_name=sender_name,
                                    text=text_body,
                                    provider="meta",
                                    timestamp=str(msg.get("timestamp", "")),
                                )
                            )
        return inbound

    async def handle_inbound_whatsapp_message(self, message: WhatsAppInboundMessage) -> None:
        """Process a single WhatsApp message asynchronously in the background."""
        # 1. Deduplicate Meta/Twilio webhook retries via Redis NX key
        is_new = await self._redis.mark_webhook_message_processed(message.message_id)
        if not is_new:
            logger.info("whatsapp_duplicate_message_skipped", message_id=message.message_id)
            return

        WHATSAPP_MESSAGES_TOTAL.labels(
            direction="inbound", provider=message.provider, status="received"
        ).inc()

        await self._provider.mark_message_as_read(message.message_id)

        normalized_sender = normalize_phone_number(message.from_number)
        session_id = f"wa:{normalized_sender}"

        session_factory = get_session_factory()
        async with session_factory() as db:
            try:
                rag_response = await self._pipeline.process_chat_request(
                    db=db,
                    request=ChatRequest(
                        session_id=session_id,
                        message=message.text,
                        channel="whatsapp",
                        user_phone=normalized_sender,
                    ),
                )
                await self._provider.send_text_message(
                    recipient_phone=message.from_number,
                    text=rag_response.answer,
                )
                WHATSAPP_MESSAGES_TOTAL.labels(
                    direction="outbound", provider=message.provider, status="sent"
                ).inc()
                logger.info(
                    "whatsapp_reply_dispatched",
                    business_number=self._settings.whatsapp_business_number,
                    sender=normalized_sender,
                    dialect=rag_response.detected_dialect.value,
                    latency_ms=rag_response.latency_ms,
                )
            except Exception as exc:
                WHATSAPP_MESSAGES_TOTAL.labels(
                    direction="outbound", provider=message.provider, status="failed"
                ).inc()
                logger.error(
                    "whatsapp_message_processing_failed",
                    message_id=message.message_id,
                    error=str(exc),
                )
