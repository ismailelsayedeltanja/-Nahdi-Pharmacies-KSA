"""WhatsApp Business Webhook endpoints (Meta Cloud API & Twilio) bound to 01024438012."""

import json

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)

from app.api.dependencies import ServiceContainer, get_container
from app.core.config import get_settings
from app.core.security import verify_meta_webhook_signature
from app.schemas.whatsapp import MetaWebhookPayload, WhatsAppInboundMessage

router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Integration (01024438012)"])


@router.get("/webhook", summary="Meta WhatsApp Cloud API Webhook Verification")
async def verify_meta_whatsapp_webhook(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    """Respond to Meta's webhook verification handshake."""
    settings = get_settings()
    if hub_mode == "subscribe" and hub_verify_token == settings.whatsapp_verify_token:
        return Response(content=hub_challenge or "", media_type="text/plain")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid WhatsApp verify token.")


@router.post("/webhook", summary="Receive Meta WhatsApp Cloud API inbound messages")
async def receive_meta_whatsapp_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    container: ServiceContainer = Depends(get_container),
) -> dict:
    """Verify HMAC signature and dispatch inbound WhatsApp messages asynchronously."""
    raw_body = await request.body()
    settings = get_settings()
    if not verify_meta_webhook_signature(raw_body, x_hub_signature_256, settings.meta_whatsapp_app_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Meta HMAC signature.")

    payload = MetaWebhookPayload(**json.loads(raw_body.decode("utf-8")))
    messages = container.whatsapp_service.extract_messages_from_meta_payload(payload)
    for msg in messages:
        background_tasks.add_task(container.whatsapp_service.handle_inbound_whatsapp_message, msg)

    return {
        "status": "accepted",
        "business_number": settings.whatsapp_business_number,
        "messages_queued": len(messages),
    }


@router.post("/twilio/webhook", summary="Receive Twilio WhatsApp inbound messages (fallback)")
async def receive_twilio_whatsapp_webhook(
    background_tasks: BackgroundTasks,
    MessageSid: str = Form(...),
    From: str = Form(...),
    Body: str = Form(...),
    ProfileName: str | None = Form(default=None),
    container: ServiceContainer = Depends(get_container),
) -> Response:
    """Handle Twilio WhatsApp webhook form-encoded payload asynchronously."""
    inbound = WhatsAppInboundMessage(
        message_id=MessageSid,
        from_number=From,
        sender_name=ProfileName,
        text=Body.strip(),
        provider="twilio",
    )
    background_tasks.add_task(container.whatsapp_service.handle_inbound_whatsapp_message, inbound)
    return Response(content="<Response></Response>", media_type="application/xml")
