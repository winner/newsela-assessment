"""Shared test fixtures for the EduContent AI service tests."""

from __future__ import annotations

import pytest
import httpx
from httpx import ASGITransport

from app.main import app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    """Async test client for the FastAPI application.
    httpx 0.20+ removed the `app=` shorthand; ASGITransport is the correct
    way to wrap an ASGI app for in-process testing.
    """
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac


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
