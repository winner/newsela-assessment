"""EduContent AI — inference gateway service.

Proxies classification requests to a BentoML subject-area classifier and
quiz-generation requests to an LLM provider (OpenAI-compatible API).
"""
"""
Hardening + observability decisions:
- Shared AsyncClient instances (connection pooling, no per-request TCP setup)
- Explicit timeouts: 10 s read on classifier, 30 s read on LLM
- LLM retry: up to 3 attempts, exponential backoff, fires on network errors
  AND 429/5xx — not just HTTPStatusError as before
- asyncio.Semaphore enforcing config.max_concurrent_llm_calls
- structlog JSON output, request_id + model_version bound via contextvars
  so every log line from the same request shares the same correlation key
- Deep health check that probes both downstreams; body carries per-service
  detail so CloudWatch alarms can alert on "degraded" without killing the
  ECS task
- Structured events on every retry, fallback, and timeout — hardening is
  visible, not silent
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
import structlog
import structlog.contextvars
from fastapi import FastAPI, HTTPException, Request
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.models import (
    ClassifyRequest,
    ClassifyResponse,
    QuizRequest,
    QuizResponse,
)


# ---------------------------------------------------------------------------
# Structured logging — JSON output, contextvars bridge for per-request binding
# ---------------------------------------------------------------------------

def _configure_logging() -> None:
    logging.basicConfig(
        format="%(message)s",
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.ExceptionRenderer(),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, settings.log_level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


_configure_logging()
log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Module-level resources — created once during lifespan, never per-request
# ---------------------------------------------------------------------------

_classifier_client: httpx.AsyncClient | None = None
_llm_client: httpx.AsyncClient | None = None
_llm_semaphore: asyncio.Semaphore | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _classifier_client, _llm_client, _llm_semaphore

    _classifier_client = httpx.AsyncClient(
        base_url=settings.classifier_service_url,
        timeout=httpx.Timeout(connect=5.0, read=10.0, write=5.0, pool=5.0),
    )
    _llm_client = httpx.AsyncClient(
        base_url=settings.llm_service_url,
        timeout=httpx.Timeout(connect=5.0, read=30.0, write=5.0, pool=5.0),
    )
    _llm_semaphore = asyncio.Semaphore(settings.max_concurrent_llm_calls)

    log.info(
        "gateway_startup",
        classifier_url=settings.classifier_service_url,
        llm_url=settings.llm_service_url,
        environment=settings.environment,
        max_concurrent_llm_calls=settings.max_concurrent_llm_calls,
    )
    yield

    await _classifier_client.aclose()
    await _llm_client.aclose()
    log.info("gateway_shutdown")


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

app = FastAPI(
    title="EduContent AI",
    version="0.4.0",
    description="Content classification and quiz generation gateway.",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Middleware — bind request_id + path to structlog contextvars for the full
# request lifetime.  Every log line emitted by this request will carry these
# fields, making logs queryable by request_id in CloudWatch Insights.
# ---------------------------------------------------------------------------

@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())

    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        request_id=request_id,
        path=request.url.path,
        method=request.method,
        environment=settings.environment,
    )

    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = round((time.perf_counter() - start) * 1000, 1)

    log.info(
        "request_complete",
        status_code=response.status_code,
        duration_ms=duration_ms,
    )
    response.headers["X-Request-ID"] = request_id
    return response


# ---------------------------------------------------------------------------
# Health — probes both downstreams; returns 200 even when degraded so ECS
# doesn't replace a healthy container when a downstream is temporarily down.
# The `status` field and `gateway_degraded` log event drive CloudWatch alarms.
# ---------------------------------------------------------------------------

@app.get("/healthz")
async def healthz():
    checks: dict[str, str] = {}
    overall_ok = True

    for name, client, path in [
        ("classifier", _classifier_client, "/healthz"),
        ("llm", _llm_client, "/healthz"),
    ]:
        try:
            resp = await client.get(path, timeout=3.0)
            if resp.status_code == 200:
                checks[name] = "ok"
            else:
                checks[name] = f"degraded:{resp.status_code}"
                overall_ok = False
        except httpx.TimeoutException:
            checks[name] = "timeout"
            overall_ok = False
            log.warning("health_check_timeout", service=name)
        except Exception as exc:
            checks[name] = "unreachable"
            overall_ok = False
            log.warning("health_check_failed", service=name, error=str(exc))

    status = "ok" if overall_ok else "degraded"
    if not overall_ok:
        log.warning("gateway_degraded", checks=checks)

    return {"status": status, "version": "0.4.0", "checks": checks}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_quiz_prompt(
    article_text: str, num_questions: int, grade_level: int
) -> list[dict[str, str]]:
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


def _current_request_id() -> str:
    return structlog.contextvars.get_contextvars().get("request_id") or str(uuid.uuid4())


# ---------------------------------------------------------------------------
# LLM call — retry discipline + semaphore + structured observability
# ---------------------------------------------------------------------------

def _should_retry_llm(exc: BaseException) -> bool:
    """Retry on transient network failures, rate limits, and server errors.

    The original code only retried on HTTPStatusError, missing connection
    errors, DNS failures, and timeouts entirely.
    """
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, httpx.RequestError):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (429, 500, 502, 503, 504)
    return False


def _log_llm_retry(retry_state: RetryCallState) -> None:
    exc = retry_state.outcome.exception() if retry_state.outcome else None
    status_code = None
    if isinstance(exc, httpx.HTTPStatusError):
        status_code = exc.response.status_code
    sleep_secs = None
    if retry_state.next_action:
        sleep_secs = round(retry_state.next_action.sleep, 2)

    log.warning(
        "llm_retry",
        attempt=retry_state.attempt_number,
        error_type=type(exc).__name__ if exc else None,
        status_code=status_code,
        error_msg=str(exc)[:200] if exc else None,
        sleep_secs=sleep_secs,
    )


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception(_should_retry_llm),
    before_sleep=_log_llm_retry,
    reraise=True,
)
async def _call_llm(messages: list[dict[str, str]], request_id: str) -> dict[str, Any]:
    """Call the LLM provider with semaphore, timeout, and retry."""
    async with _llm_semaphore:
        response = await _llm_client.post(
            "/v1/chat/completions",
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

@app.post("/api/v1/classify", response_model=ClassifyResponse)
async def classify_content(req: ClassifyRequest) -> ClassifyResponse:
    """Classify article content by subject area."""
    request_id = _current_request_id()

    log.info(
        "classify_start",
        grade_level=req.grade_level,
        text_len=len(req.article_text),
    )

    start = time.perf_counter()
    try:
        resp = await _classifier_client.post(
            "/predict",
            json={"text": req.article_text, "grade_level": req.grade_level},
        )
        resp.raise_for_status()
        result = resp.json()
    except httpx.TimeoutException as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        log.warning(
            "classifier_timeout",
            duration_ms=duration_ms,
            error=str(exc),
        )
        return _classifier_degraded_response(request_id)
    except httpx.HTTPStatusError as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        log.warning(
            "classifier_error",
            status_code=exc.response.status_code,
            duration_ms=duration_ms,
        )
        return _classifier_degraded_response(request_id)
    except Exception as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        log.warning(
            "classifier_call_failed",
            error_type=type(exc).__name__,
            error=str(exc),
            duration_ms=duration_ms,
        )
        return _classifier_degraded_response(request_id)

    duration_ms = round((time.perf_counter() - start) * 1000, 1)
    model_version = result.get("model_version", "unknown")

    # Bind model_version into per-request log context so any downstream log
    # events (e.g. if classify + quiz are chained by a caller) stay correlated.
    structlog.contextvars.bind_contextvars(model_version=model_version)

    log.info(
        "classify_complete",
        model_version=model_version,
        duration_ms=duration_ms,
        num_predictions=len(result.get("predictions", {})),
    )

    return ClassifyResponse(
        request_id=request_id,
        predictions=result.get("predictions", {}),
        model_version=model_version,
    )


def _classifier_degraded_response(request_id: str) -> ClassifyResponse:
    log.warning("classifier_degraded_fallback")
    return ClassifyResponse(
        request_id=request_id,
        predictions={},
        model_version="unknown",
        degraded=True,
    )


# ---------------------------------------------------------------------------
# POST /api/v1/generate-quiz
# ---------------------------------------------------------------------------

@app.post("/api/v1/generate-quiz", response_model=QuizResponse)
async def generate_quiz(req: QuizRequest) -> QuizResponse:
    """Generate quiz questions from article content via LLM."""
    request_id = _current_request_id()

    log.info(
        "quiz_generation_start",
        num_questions=req.num_questions,
        grade_level=req.grade_level,
        text_len=len(req.article_text),
        language=req.language,
    )

    messages = _build_quiz_prompt(req.article_text, req.num_questions, req.grade_level)

    start = time.perf_counter()
    try:
        llm_response = await _call_llm(messages, request_id)
    except httpx.TimeoutException as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        log.error(
            "llm_timeout",
            duration_ms=duration_ms,
            error=str(exc),
        )
        raise HTTPException(status_code=504, detail="LLM provider timed out")
    except Exception as exc:
        duration_ms = round((time.perf_counter() - start) * 1000, 1)
        log.error(
            "llm_call_failed",
            error_type=type(exc).__name__,
            error=str(exc)[:400],
            duration_ms=duration_ms,
        )
        raise HTTPException(status_code=502, detail="LLM provider unavailable")

    duration_ms = round((time.perf_counter() - start) * 1000, 1)
    choices = llm_response.get("choices", [])

    if not choices:
        log.warning(
            "llm_empty_choices",
            model=llm_response.get("model", "unknown"),
            duration_ms=duration_ms,
        )
        raise HTTPException(status_code=502, detail="LLM provider returned empty response")

    raw_content = choices[0]["message"]["content"]
    try:
        questions = json.loads(raw_content)
    except json.JSONDecodeError:
        log.warning(
            "llm_invalid_json",
            raw_preview=raw_content[:200],
            duration_ms=duration_ms,
        )
        questions = [{"question": raw_content, "choices": [], "answer": ""}]

    usage = llm_response.get("usage") or {}
    model = llm_response.get("model", "unknown")

    log.info(
        "quiz_generation_complete",
        model=model,
        num_questions=len(questions),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        duration_ms=duration_ms,
    )

    structlog.contextvars.bind_contextvars(llm_model=model)

    return QuizResponse(
        request_id=request_id,
        questions=questions,
        model=model,
        usage=usage or None,
    )
