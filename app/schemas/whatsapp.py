"""Pydantic v2 schemas for Meta WhatsApp Cloud API inbound webhooks."""

from pydantic import BaseModel, Field


class WhatsAppTextBody(BaseModel):
    body: str


class WhatsAppInboundMessage(BaseModel):
    """Normalized WhatsApp message extracted from Meta or Twilio webhook payloads."""

    message_id: str
    from_number: str
    sender_name: str | None = None
    text: str
    provider: str = "meta"
    timestamp: str | None = None


class MetaWebhookPayload(BaseModel):
    """Top-level Meta WhatsApp Cloud API webhook notification envelope."""

    object: str = "whatsapp_business_account"
    entry: list[dict] = Field(default_factory=list)
