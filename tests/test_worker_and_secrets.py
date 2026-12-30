"""Unit tests for ARQ background worker and Docker/Kubernetes secrets resolution."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import _resolve_secrets_dir
from app.schemas.ingest import IngestJobAcceptedResponse, IngestJobStatusResponse
from app.workers import arq_worker


def test_resolve_secrets_dir_returns_path_when_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    assert _resolve_secrets_dir() == str(tmp_path)


def test_resolve_secrets_dir_returns_none_when_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does_not_exist"
    monkeypatch.setenv("SECRETS_DIR", str(missing))
    assert _resolve_secrets_dir() is None


def test_ingest_job_schemas_validation() -> None:
    accepted = IngestJobAcceptedResponse(
        job_id="job_abc123",
        filename="catalog.pdf",
        category="pharmacy",
        language="ar",
    )
    assert accepted.status == "queued"

    status_resp = IngestJobStatusResponse(
        job_id="job_abc123",
        status="complete",
        result={"chunks_indexed": 12},
    )
    assert status_resp.error is None
    assert status_resp.result == {"chunks_indexed": 12}


def test_get_arq_redis_settings_parses_dsn() -> None:
    settings = arq_worker.get_arq_redis_settings()
    assert settings.port > 0
    assert settings.host


@pytest.mark.asyncio
async def test_ingest_file_job_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        arq_worker,
        "parse_uploaded_file_to_chunks",
        lambda **_: [{"text": "Panadol 500mg"}, {"text": "Dosage guide"}],
    )
    upsert_mock = AsyncMock(return_value=2)
    fake_container = SimpleNamespace(
        qdrant_store=SimpleNamespace(upsert_document_chunks=upsert_mock)
    )

    result = await arq_worker.ingest_file_job(
        {"container": fake_container},
        filename="nahdi_sample.pdf",
        raw_bytes=b"%PDF-1.4 sample",
        category="pharmacy",
        language="ar",
    )

    assert result["status"] == "indexed"
    assert result["chunks_indexed"] == 2
    assert result["documents_processed"] == 1
    upsert_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_ingest_file_job_raises_when_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arq_worker, "parse_uploaded_file_to_chunks", lambda **_: [])
    fake_container = SimpleNamespace(
        qdrant_store=SimpleNamespace(upsert_document_chunks=AsyncMock())
    )

    with pytest.raises(ValueError, match="No text extracted"):
        await arq_worker.ingest_file_job(
            {"container": fake_container},
            filename="scanned.pdf",
            raw_bytes=b"%PDF-1.4 empty",
        )


@pytest.mark.asyncio
async def test_enqueue_ingest_file_job_with_mock_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = False

    class _FakePool:
        async def enqueue_job(self, fn_name: str, **kwargs: object) -> SimpleNamespace:
            assert fn_name == "ingest_file_job"
            assert kwargs["filename"] == "doc.json"
            return SimpleNamespace(job_id="arq_job_999")

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(arq_worker, "create_pool", AsyncMock(return_value=_FakePool()))

    job_id = await arq_worker.enqueue_ingest_file_job(
        filename="doc.json",
        raw_bytes=b"{}",
        category="general",
        language="ar",
    )
    assert job_id == "arq_job_999"
    assert closed is True
