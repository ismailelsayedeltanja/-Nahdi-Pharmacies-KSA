"""Locust load test for Nahdi Pharmacy Advanced RAG API.

Usage:
    locust -f tests/load/locustfile.py --headless -u 15 -r 3 -t 20s --host http://127.0.0.1:8000
"""

from __future__ import annotations

import os
from pathlib import Path

from locust import HttpUser, between, task


def _read_admin_key() -> str:
    env_val = os.getenv("ADMIN_API_KEY", "").strip()
    if env_val:
        return env_val
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("ADMIN_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


class NahdiAPIUser(HttpUser):
    """Simulates concurrent clients hitting readiness, stats, and liveness endpoints."""

    wait_time = between(0.2, 1.0)

    def on_start(self) -> None:
        key = _read_admin_key()
        self.admin_headers = {"X-API-Key": key} if key else {}

    @task(5)
    def check_readiness(self) -> None:
        with self.client.get(
            "/api/v1/health/ready",
            name="/api/v1/health/ready",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 429):
                resp.success()

    @task(3)
    def check_qdrant_stats(self) -> None:
        with self.client.get(
            "/api/v1/ingest/stats",
            headers=self.admin_headers,
            name="/api/v1/ingest/stats",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 429):
                resp.success()

    @task(2)
    def check_liveness(self) -> None:
        self.client.get("/api/v1/health/live", name="/api/v1/health/live")
