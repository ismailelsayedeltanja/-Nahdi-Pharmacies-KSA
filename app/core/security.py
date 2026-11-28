"""Security utilities: WhatsApp HMAC signature verification and phone number normalization."""

import hashlib
import hmac
import re


def normalize_phone_number(phone: str) -> str:
    """Normalize local Egyptian/Saudi or E.164 phone numbers into digits-only E.164 form.

    Examples:
        '01024438012' -> '+201024438012'
        '0501234567'  -> '+966501234567'
        'whatsapp:+201024438012' -> '+201024438012'
    """
    cleaned = phone.strip().replace("whatsapp:", "")
    digits = re.sub(r"[^\d+]", "", cleaned)

    if digits.startswith("+"):
        return digits
    if digits.startswith("00"):
        return f"+{digits[2:]}"
    # Egyptian mobile (010, 011, 012, 015)
    if re.fullmatch(r"01[0125]\d{8}", digits):
        return f"+20{digits[1:]}"
    # Saudi mobile (05x)
    if re.fullmatch(r"05\d{8}", digits):
        return f"+966{digits[1:]}"
    return f"+{digits}" if digits else ""


def verify_meta_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
) -> bool:
    """Verify Meta WhatsApp Cloud API X-Hub-Signature-256 header using constant-time HMAC."""
    if not app_secret:
        # Allow unsigned local testing only when app_secret is intentionally left empty
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False

    received_signature = signature_header.removeprefix("sha256=").strip()
    expected_signature = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_signature, received_signature)
