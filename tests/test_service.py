"""Tests for the EduContent AI inference service.

Basic happy-path tests are provided. Candidates should add failure-path tests.
"""

from __future__ import annotations

import httpx
import pytest


pytestmark = pytest.mark.anyio


async def test_healthz(client):
    """Smoke test — the health endpoint should always return 200."""
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_classify_happy_path(client, sample_classify_payload, respx_mock):
    """Classifier returns a valid prediction — service should proxy it through."""
    respx_mock.post("http://localhost:8001/predict").mock(
        return_value=httpx.Response(
            200,
            json={
                "predictions": {
                    "ELA": 0.1,
                    "Science": 0.7,
                    "Social Studies": 0.1,
                    "Math": 0.1,
                },
                "model_version": "subject-classifier-v2.1.0",
            },
        )
    )

    resp = await client.post("/api/v1/classify", json=sample_classify_payload)
    assert resp.status_code == 200

    body = resp.json()
    assert "Science" in body["predictions"]
    assert body["model_version"] == "subject-classifier-v2.1.0"


# ---------------------------------------------------------------------------
# TODO: Add failure-path tests below
# ---------------------------------------------------------------------------
