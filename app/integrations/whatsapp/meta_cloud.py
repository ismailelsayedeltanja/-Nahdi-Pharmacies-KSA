"""Meta WhatsApp Cloud API Provider (pre-configured for Nahdi business number 01024438012)."""

import httpx

from app.core.config import get_settings
from app.core.exceptions import WhatsAppDeliveryError
from app.core.logging import get_logger
from app.integrations.whatsapp.base import WhatsAppProvider

logger = get_logger(__name__)


class MetaWhatsAppCloudProvider(WhatsAppProvider):
    """Sends replies and read receipts via Meta Graph API WhatsApp Business Cloud."""

    def __init__(self) -> None:
        self._settings = get_settings()

    @property
    def _messages_url(self) -> str:
        return (
            f"https://graph.facebook.com/{self._settings.meta_whatsapp_api_version}/"
            f"{self._settings.meta_whatsapp_phone_number_id}/messages"
        )

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._settings.meta_whatsapp_access_token}",
            "Content-Type": "application/json",
        }

    async def send_text_message(self, recipient_phone: str, text: str) -> dict:
        """Deliver a WhatsApp text reply to recipient_phone via Meta Cloud API."""
        if not self._settings.meta_whatsapp_access_token or not self._settings.meta_whatsapp_phone_number_id:
            logger.warning(
                "meta_whatsapp_credentials_not_configured_dry_run",
                business_number=self._settings.whatsapp_business_number,
                recipient=recipient_phone,
            )
            return {"status": "dry_run", "recipient": recipient_phone, "preview": text[:120]}

        clean_to = recipient_phone.replace("+", "").replace("whatsapp:", "").strip()
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": clean_to,
            "type": "text",
            "text": {"preview_url": False, "body": text[:4096]},
        }

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(self._messages_url, headers=self._headers, json=payload)
            if resp.status_code >= 400:
                logger.error(
                    "meta_whatsapp_send_failed",
                    status_code=resp.status_code,
                    response=resp.text,
                )
                raise WhatsAppDeliveryError(f"Meta WhatsApp API error {resp.status_code}: {resp.text}")
            return resp.json()  # type: ignore[no-any-return]

    async def mark_message_as_read(self, message_id: str) -> None:
        """Mark an incoming WhatsApp message as read."""
        if not self._settings.meta_whatsapp_access_token or not self._settings.meta_whatsapp_phone_number_id:
            return
        payload = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": message_id,
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(self._messages_url, headers=self._headers, json=payload)
        except Exception as exc:
            logger.warning("meta_whatsapp_mark_read_failed", message_id=message_id, error=str(exc))
