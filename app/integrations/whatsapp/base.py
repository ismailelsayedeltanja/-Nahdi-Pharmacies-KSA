"""Abstract WhatsApp provider contract."""

from abc import ABC, abstractmethod


class WhatsAppProvider(ABC):
    """Strategy interface implemented by Meta WhatsApp Cloud API and Twilio providers."""

    @abstractmethod
    async def send_text_message(self, recipient_phone: str, text: str) -> dict:
        """Send a plain text message to a WhatsApp user."""

    @abstractmethod
    async def mark_message_as_read(self, message_id: str) -> None:
        """Send blue-tick read receipt when supported by the provider."""
