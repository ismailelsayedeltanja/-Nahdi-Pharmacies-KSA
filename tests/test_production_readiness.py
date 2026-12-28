"""Production-readiness unit tests for Config, Vision, Ingest validation, and SSE framing."""

from __future__ import annotations

import io
import json

import pytest
from fastapi import HTTPException
from PIL import Image
from pydantic import ValidationError

from app.api.v1.chat import _format_sse_data, _format_sse_error
from app.api.v1.ingest import _validate_ingest_labels
from app.core.config import Settings
from app.rag.vision_service import optimize_medication_image, optimize_medication_image_async
from app.schemas.ingest import IngestTextRequest


def _make_sample_png(width: int = 1600, height: int = 1200) -> bytes:
    """Create an in-memory RGBA PNG image for deterministic Vision compression tests."""
    img = Image.new("RGBA", (width, height), (13, 122, 111, 200))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.unit
def test_settings_cloud_postgres_url_upgrade_and_secret_masking() -> None:
    cfg = Settings(
        _env_file=None,
        app_env="production",
        database_url="postgres://user:pass@db.example.com:5432/nahdi",
        groq_api_key="gsk_super_secret_test_value_123456",
        admin_api_key="admin_strong_secret_key_1234567890",
        api_secret_key="app_strong_secret_key_1234567890",
    )
    assert cfg.database_url == "postgresql+asyncpg://user:pass@db.example.com:5432/nahdi"
    rendered = repr(cfg)
    assert "gsk_super_secret_test_value_123456" not in rendered
    assert "admin_strong_secret_key_1234567890" not in rendered
    assert "db.example.com" not in rendered


@pytest.mark.unit
def test_settings_rejects_rerank_larger_than_retrieval() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            rag_top_k_retrieval=5,
            rag_top_k_rerank=10,
        )


@pytest.mark.unit
def test_settings_runtime_security_catches_weak_prod_keys() -> None:
    cfg = Settings(
        _env_file=None,
        app_env="production",
        app_debug=True,
        allowed_origins="*",
        api_secret_key="short",
        admin_api_key="",
        groq_api_key="",
        postgres_password="change-me-password",
    )
    issues = cfg.validate_runtime_security()
    joined = "\n".join(issues)
    assert "APP_DEBUG" in joined
    assert "ALLOWED_ORIGINS" in joined
    assert "API_SECRET_KEY" in joined
    assert "ADMIN_API_KEY" in joined
    assert "GROQ_API_KEY" in joined
    assert "placeholder" in joined.lower()


@pytest.mark.unit
def test_vision_optimize_medication_image_compresses_rgba_to_webp() -> None:
    raw_png = _make_sample_png(width=1600, height=800)
    result = optimize_medication_image(raw_png, max_dimension=800, webp_quality=80)

    assert result.width == 800
    assert result.height == 400
    assert result.data_uri.startswith("data:image/webp;base64,")
    assert result.compressed_bytes_size > 0
    assert len(result.webp_bytes) == result.compressed_bytes_size


@pytest.mark.unit
async def test_vision_optimize_medication_image_async_and_invalid_input() -> None:
    raw_png = _make_sample_png(width=600, height=600)
    result = await optimize_medication_image_async(raw_png, max_dimension=512)
    assert result.width == 512
    assert result.height == 512

    with pytest.raises(ValueError, match="empty"):
        optimize_medication_image(b"")

    with pytest.raises(ValueError, match="Invalid"):
        optimize_medication_image(b"not-a-real-image-payload")


@pytest.mark.unit
def test_ingest_labels_and_schema_accept_bilingual_and_reject_injection() -> None:
    cat, lang = _validate_ingest_labels("pharmacy_info", "Bilingual")
    assert cat == "pharmacy_info"
    assert lang == "bilingual"

    cat_sa, lang_sa = _validate_ingest_labels("general", "ar-SA")
    assert cat_sa == "general"
    assert lang_sa == "ar-sa"

    with pytest.raises(HTTPException) as exc_info:
        _validate_ingest_labels("general", "ar; DROP TABLE")
    assert exc_info.value.status_code == 422

    req = IngestTextRequest(
        title="Nahdi Delivery Guide",
        content="Fast delivery details for Nahdi Pharmacies across Saudi Arabia.",
        category="delivery",
        language="bilingual",
    )
    assert req.language == "bilingual"


@pytest.mark.unit
def test_sse_framing_prevents_newline_injection_and_formats_error() -> None:
    frame = _format_sse_data("line1\r\nline2\nline3")
    assert frame == "data: line1\ndata: line2\ndata: line3\n\n"

    err_frame = _format_sse_error("StreamTimeoutError", "Timed out", "req-123")
    assert err_frame.startswith("event: error\ndata: ")
    payload_str = err_frame.split("data: ", 1)[1].strip()
    payload = json.loads(payload_str)
    assert payload == {
        "error": "StreamTimeoutError",
        "detail": "Timed out",
        "request_id": "req-123",
    }
