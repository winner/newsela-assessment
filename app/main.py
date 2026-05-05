"""EduContent AI — inference gateway service.

Proxies classification requests to a BentoML subject-area classifier and
quiz-generation requests to an LLM provider (OpenAI-compatible API).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from tenacity import retry, stop_after_attempt, wait_fixed, retry_if_exception_type

from app.config import settings
from app.models import (
    ClassifyRequest,
    ClassifyResponse,
    QuizRequest,
    QuizResponse,
)

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="EduContent AI",
    version="0.4.0",
    description="Content classification and quiz generation gateway.",
)


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

@app.get("/healthz")
async def healthz():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_quiz_prompt(article_text: str, num_questions: int, grade_level: int) -> list[dict[str, str]]:
    """Build the chat-completion messages list for quiz generation."""
    system_msg = (
        "You are an expert educational content designer. Generate quiz questions "
        "appropriate for the given grade level. Return valid JSON: a list of objects "
        'with keys "question", "choices" (list of 4 strings), and "answer" (the correct choice).'
    )
    user_msg = (
        f"Article:\n{article_text}\n\n"
        f"Generate exactly {num_questions} multiple-choice questions for grade {grade_level}."
    )
    return [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_msg},
    ]


def _log_request(endpoint: str, request_data: dict[str, Any], request_id: str) -> None:
    """Fire-and-forget request logging for audit trail."""
    logger.info(
        f"request_logged endpoint={endpoint} request_id={request_id} "
        f"payload_keys={list(request_data.keys())}"
    )


# ---------------------------------------------------------------------------
# LLM call with retry
# ---------------------------------------------------------------------------

@retry(
    stop=stop_after_attempt(3),
    wait=wait_fixed(1),
    retry=retry_if_exception_type(httpx.HTTPStatusError),
)
async def _call_llm(messages: list[dict[str, str]], request_id: str) -> dict[str, Any]:
    """Call the LLM provider with retry logic."""
    async with httpx.AsyncClient() as client:
        response = await client.post(
            f"{settings.llm_service_url}/v1/chat/completions",
            json={
                "model": "gpt-4o-mini",
                "messages": messages,
                "temperature": 0.7,
            },
            headers={
                "Authorization": f"Bearer {settings.llm_api_key}",
                "X-Request-ID": request_id,
            },
        )
        response.raise_for_status()
        return response.json()


# ---------------------------------------------------------------------------
# POST /api/v1/classify
# ---------------------------------------------------------------------------

@app.post(
    "/api/v1/classify",
    response_model=ClassifyResponse,
)
async def classify_content(
    req: ClassifyRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> ClassifyResponse:
    """Classify article content by subject area."""
    request_id = str(uuid.uuid4())

    # Schedule audit log — capture request for async logging
    background_tasks.add_task(
        lambda: _log_request("/api/v1/classify", req.model_dump(), request_id)
    )

    logger.info(
        f"classify_start request_id={request_id} grade_level={req.grade_level} "
        f"text_len={len(req.article_text)}"
    )

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{settings.classifier_service_url}/predict",
                json={
                    "text": req.article_text,
                    "grade_level": req.grade_level,
                },
                timeout=60,
            )
            resp.raise_for_status()
            result = resp.json()
    except Exception:
        logger.warning(f"classifier_call_failed request_id={request_id}", exc_info=True)
        return ClassifyResponse(
            request_id=request_id,
            predictions={},
            model_version="unknown",
        )

    logger.info(f"classify_complete request_id={request_id}")

    return ClassifyResponse(
        request_id=request_id,
        predictions=result.get("predictions", {}),
        model_version=result.get("model_version", "unknown"),
    )


# ---------------------------------------------------------------------------
# POST /api/v1/generate-quiz
# ---------------------------------------------------------------------------

@app.post(
    "/api/v1/generate-quiz",
    response_model=QuizResponse,
)
async def generate_quiz(
    req: QuizRequest,
    background_tasks: BackgroundTasks,
    request: Request,
) -> QuizResponse:
    """Generate quiz questions from article content via LLM."""
    request_id = str(uuid.uuid4())

    # Schedule audit log
    background_tasks.add_task(
        lambda: _log_request("/api/v1/generate-quiz", req.model_dump(), request_id)
    )

    logger.info(
        f"quiz_generation_start request_id={request_id} num_questions={req.num_questions} "
        f"grade_level={req.grade_level} text_len={len(req.article_text)}"
    )

    messages = _build_quiz_prompt(req.article_text, req.num_questions, req.grade_level)

    try:
        llm_response = await _call_llm(messages, request_id)
    except Exception as exc:
        logger.error(f"llm_call_failed request_id={request_id} error={exc}")
        raise HTTPException(
            status_code=500,
            detail=f"LLM provider error: {exc}",
        )

    # Parse the LLM response
    choices = llm_response.get("choices", [])
    if not choices:
        raise HTTPException(status_code=502, detail="Empty response from LLM provider")

    import json

    raw_content = choices[0]["message"]["content"]
    try:
        questions = json.loads(raw_content)
    except json.JSONDecodeError:
        logger.warning(f"llm_returned_invalid_json request_id={request_id} raw={raw_content[:200]}")
        questions = [{"question": raw_content, "choices": [], "answer": ""}]

    logger.info(f"quiz_generation_complete request_id={request_id} num_questions={len(questions)}")

    return QuizResponse(
        request_id=request_id,
        questions=questions,
        model=llm_response.get("model", "unknown"),
        usage=llm_response.get("usage"),
    )


# ---------------------------------------------------------------------------
# Missing import — intentionally at the bottom to mirror real code debt.
# ---------------------------------------------------------------------------
from fastapi import HTTPException  # noqa: E402
