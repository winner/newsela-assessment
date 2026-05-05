"""Shared test fixtures for the EduContent AI service tests."""

from __future__ import annotations

import asyncio

import httpx
import pytest
from httpx import ASGITransport

import app.main as main_module
from app.main import app
from app.config import settings


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    """Async test client for the FastAPI application.

    httpx 0.20+ removed the `app=` shorthand; ASGITransport is the correct
    way to wrap an ASGI app for in-process testing.

    ASGITransport does not send ASGI lifespan events, so we initialize the
    shared module-level clients manually here instead of relying on the
    lifespan handler.  This mirrors exactly what lifespan does, keeping tests
    fast and isolated.
    """
    main_module._classifier_client = httpx.AsyncClient(
        base_url=settings.classifier_service_url,
        timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0),
    )
    main_module._llm_client = httpx.AsyncClient(
        base_url=settings.llm_service_url,
        timeout=httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0),
    )
    main_module._llm_semaphore = asyncio.Semaphore(settings.max_concurrent_llm_calls)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac

    await main_module._classifier_client.aclose()
    await main_module._llm_client.aclose()
    main_module._classifier_client = None
    main_module._llm_client = None
    main_module._llm_semaphore = None


@pytest.fixture
def sample_classify_payload() -> dict:
    return {
        "article_text": "Photosynthesis is the process by which green plants convert sunlight into energy.",
        "grade_level": 5,
    }


@pytest.fixture
def sample_quiz_payload() -> dict:
    return {
        "article_text": (
            "The water cycle is a continuous process that describes how water moves "
            "through the Earth's systems. Water evaporates from oceans and lakes, rises "
            "into the atmosphere, condenses into clouds, and falls back to Earth as "
            "precipitation. This cycle is essential for all life on Earth and plays a "
            "crucial role in weather patterns and climate."
        ),
        "num_questions": 3,
        "grade_level": 4,
    }
