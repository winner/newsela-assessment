"""Tests for the EduContent AI inference service.

All tests here exercise failure paths, not happy paths — they prove that the
hardening added in app/main.py actually works under the conditions it was
designed for.
"""

from __future__ import annotations

import httpx
import pytest

pytestmark = pytest.mark.anyio


async def test_healthz(client):
    """Smoke test — the health endpoint should always return 200."""
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] in ("ok", "degraded")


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
# Hardening: classifier timeout → degraded fallback (not 500)
# ---------------------------------------------------------------------------

async def test_classify_timeout_returns_degraded_not_500(
    client, sample_classify_payload, respx_mock
):
    """When the classifier times out, the gateway returns a valid degraded
    response (200 with degraded=True, empty predictions) instead of crashing.

    This exercises the timeout hardening: the 10 s Timeout on _classifier_client
    and the except-TimeoutException branch that emits classifier_timeout and
    returns a graceful fallback rather than propagating a 500.
    """
    respx_mock.post("http://localhost:8001/predict").mock(
        side_effect=httpx.TimeoutException("read timed out")
    )

    resp = await client.post("/api/v1/classify", json=sample_classify_payload)

    assert resp.status_code == 200
    body = resp.json()
    assert body["predictions"] == {}
    assert body["model_version"] == "unknown"
    assert body["degraded"] is True


# ---------------------------------------------------------------------------
# Hardening: LLM retry fires on 500 and succeeds on the third attempt
# ---------------------------------------------------------------------------

async def test_llm_retries_on_server_error_and_succeeds(
    client, sample_quiz_payload, respx_mock
):
    """LLM endpoint retries up to 3 times on 500s and returns 200 when a
    later attempt succeeds.

    This exercises the retry policy: _should_retry_llm returns True for 5xx,
    wait_exponential provides backoff, and the successful third call is returned
    to the caller.  The test verifies exactly 3 upstream calls were made.
    """
    call_count = 0

    def _side_effect(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            return httpx.Response(500, json={"error": "simulated server error"})
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": (
                                '[{"question": "What is the water cycle?",'
                                ' "choices": ["A", "B", "C", "D"], "answer": "A"}]'
                            ),
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 20,
                    "total_tokens": 30,
                },
            },
        )

    respx_mock.post("http://localhost:8002/v1/chat/completions").mock(
        side_effect=_side_effect
    )

    resp = await client.post("/api/v1/generate-quiz", json=sample_quiz_payload)

    assert resp.status_code == 200
    body = resp.json()
    assert len(body["questions"]) == 1
    assert call_count == 3  # proved the retry fired twice before succeeding


# ---------------------------------------------------------------------------
# Hardening: LLM empty choices → 502, not 200 with no questions
# ---------------------------------------------------------------------------

async def test_llm_empty_choices_returns_502(
    client, sample_quiz_payload, respx_mock
):
    """When the LLM returns a 200 with an empty choices array, the gateway
    must return 502, not silently produce a QuizResponse with no questions.

    This exercises LLM output validation: the service treats a well-formed
    but empty choices response as a provider-side error and tells the caller
    explicitly, rather than passing an empty question list downstream.
    """
    respx_mock.post("http://localhost:8002/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-empty",
                "model": "gpt-4o-mini",
                "choices": [],
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            },
        )
    )

    resp = await client.post("/api/v1/generate-quiz", json=sample_quiz_payload)

    assert resp.status_code == 502
    assert "empty" in resp.json()["detail"].lower() or "response" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Hardening: classifier 5xx → degraded fallback (not 500)
# ---------------------------------------------------------------------------

async def test_classify_upstream_500_returns_degraded(
    client, sample_classify_payload, respx_mock
):
    """When the classifier returns 500, the gateway returns a degraded fallback
    rather than propagating the error.

    This proves the except-HTTPStatusError branch: the gateway is resilient to
    classifier unavailability and callers get a predictable, documentable
    response shape rather than an unexpected 502.
    """
    respx_mock.post("http://localhost:8001/predict").mock(
        return_value=httpx.Response(500, json={"detail": "model inference failed"})
    )

    resp = await client.post("/api/v1/classify", json=sample_classify_payload)

    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["predictions"] == {}
