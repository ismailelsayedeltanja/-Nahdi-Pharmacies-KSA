"""Twilio WhatsApp Provider (alternative fallback provider for 01024438012 / +201024438012)."""

import httpx

from app.core.config import get_settings
from app.core.exceptions import WhatsAppDeliveryError
from app.core.logging import get_logger
from app.core.security import normalize_phone_number
from app.integrations.whatsapp.base import WhatsAppProvider

logger = get_logger(__name__)


class TwilioWhatsAppProvider(WhatsAppProvider):
    """Sends WhatsApp replies via Twilio Programmable Messaging REST API."""

    def __init__(self) -> None:
        self._settings = get_settings()

    async def send_text_message(self, recipient_phone: str, text: str) -> dict:
        if not self._settings.twilio_account_sid or not self._settings.twilio_auth_token:
            logger.warning(
                "twilio_credentials_not_configured_dry_run",
                recipient=recipient_phone,
            )
            return {"status": "dry_run", "recipient": recipient_phone, "preview": text[:120]}

        e164_to = normalize_phone_number(recipient_phone)
        url = (
            f"https://api.twilio.com/2010-04-01/Accounts/"
            f"{self._settings.twilio_account_sid}/Messages.json"
        )
        form_data = {
            "From": self._settings.twilio_whatsapp_from,
            "To": f"whatsapp:{e164_to}",
            "Body": text[:1600],
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                url,
                auth=(self._settings.twilio_account_sid, self._settings.twilio_auth_token),
                data=form_data,
            )
            if resp.status_code >= 400:
                raise WhatsAppDeliveryError(f"Twilio WhatsApp error {resp.status_code}: {resp.text}")
            return resp.json()  # type: ignore[no-any-return]

    async def mark_message_as_read(self, message_id: str) -> None:
        return None
