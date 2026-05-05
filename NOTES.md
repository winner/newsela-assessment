# Notes

## What I completed

**Task 1 — Readiness review** (`readiness_review.md`)
Identified 11 gaps across both dimensions — hardening/resilience and observability — organized by category rather than line-level bugs. Noted the Pydantic v2 mutable-default pattern on `ClassifyRequest.content_ids` (safe in v2, not a bug).

**Task 2 — Prioritization plan** (in `readiness_review.md`)
Selected 5 items covering both dimensions. The selection satisfies all three hard constraints: both dimensions represented, explicit LLM-specific resilience item (retry + semaphore), and an explicit integration item (P5: classifier model_version bound to log context so it appears on LLM-path log lines too). Deprioritized input size ceiling and JWT auth with scenario-specific reasoning.

**Task 3 — Implementation** (`app/main.py`, `app/models.py`)
- Replaced ad-hoc logging with structlog configured for JSON output
- Added HTTP middleware that binds `request_id` and `path` to contextvars — every log line inherits these automatically
- Created shared `AsyncClient` instances in a FastAPI lifespan handler (one per downstream), eliminating per-request TCP churn
- Classifier timeout: 10 s read (was 60 s); LLM timeout: 30 s read + 5 s connect
- LLM retry now fires on `TimeoutException`, `ConnectError`, `RemoteProtocolError`, and all 429/5xx — not just `HTTPStatusError` as before
- `asyncio.Semaphore` wired to `config.max_concurrent_llm_calls`
- Structured events on every retry (`llm_retry`), fallback (`classifier_degraded_fallback`), timeout, and completion
- Deep health check that probes both downstreams; returns `status: "degraded"` when either is unreachable
- `ClassifyResponse.degraded: bool` added so callers have a machine-readable signal
- `model_version` bound to contextvars after classify so it shows on all subsequent log lines in the same request
- Removed the misplaced `from fastapi import HTTPException` at the bottom of the file; moved to top-level imports

**Task 4a — Tests** (`tests/test_service.py`, `tests/conftest.py`)
- Fixed conftest: `httpx.AsyncClient(app=app, ...)` → `AsyncClient(transport=ASGITransport(app=app), ...)` (httpx 0.20+ API)
- Added 4 tests, all failure-path:
  - Classifier timeout → degraded response (not 500)
  - Classifier 500 → degraded response (not 500)
  - LLM retry fires on server error, succeeds on 3rd attempt, call_count asserted
  - LLM empty choices → 502 (not 200 with empty questions)

**Task 4b — Incident walkthrough** (`incident_walkthrough.md`)
Covered: 6 signals I'd want at 3 AM with rationale tied to instrumentation choices; a full triage walkthrough of the "LLM returns empty choices" scenario using the structured log events; a non-obvious failure mode (silent token inflation causing SLA breach without triggering error-rate alarms).

**Task 5 — Pipeline design** (`pipeline_design.md`)
Full RFC with: Mermaid architecture diagram closing the feedback loop (production monitoring → retraining trigger → training → registry → deploy → serving → monitoring); component choices with trade-off defense for all 8 required areas; 3 pipeline-specific failure modes with concrete mitigations; canary deployment strategy with staged promotion gates and automated rollback; integration section showing how `model_version` stays consistent from registry through gateway logs; deprioritization of feature store, automated label quality, and multi-region with scenario-tied reasoning.

**Monitoring artifacts** (`monitoring/`)
- `cloudwatch_dashboard.json` — CloudWatch dashboard with widgets for request rate, error rate, latency, retry volume, degraded fallback events, and token usage
- `cloudwatch_alarms.json` — Alarm definitions for error rate, classifier degraded rate, LLM retry storm, and gateway degraded health
- `log_insights_queries.md` — Ready-to-run CloudWatch Insights queries for the most common on-call scenarios

---

## What I'd do with more time

**Circuit breaker on the LLM path.** The retry policy handles transient failures, but a sustained LLM outage will exhaust retries on every request for the duration of the outage. A circuit breaker (e.g. `circuitbreaker` library, or a manual half-open pattern) would fast-fail LLM requests when the error rate crosses a threshold, shedding load rather than amplifying it. This is the natural next step after the retry work.

**Rate-limit-aware retry for 429.** The current policy uses `wait_exponential` for 429s but ignores the `Retry-After` header the mock LLM provider sends. In production, `Retry-After` is more accurate than exponential backoff — waiting 2 s when the provider says "wait 30 s" just wastes 3 retry slots. I'd parse the header in `_log_llm_retry` and pass it to a `wait_combine(wait_exponential(...), wait_retry_after(...))` chain.

**Actual metric emission (not just log-based metrics).** The CloudWatch alarms in `monitoring/` are driven by Metric Filters on log events, which have up to 60-second lag and require the log group to exist before the filter can be created. A proper Prometheus/OpenTelemetry setup with `prometheus_fastapi_instrumentator` would give real-time metrics with sub-second resolution, which matters for rapid incident triage. I deprioritized it because log-based metrics are zero additional infra for an ECS/CloudWatch stack and get you 80% of the value.

**Max-length validation on `article_text`.** As noted in the readiness review, this should be at the API Gateway layer, but if the service is exposed without an API Gateway, adding `max_length=50_000` to the Pydantic field is a one-liner. I'd do it once the topology is confirmed.

**`asyncio_mode = "auto"` in `pytest.ini`.** The test suite relies on anyio's pytest plugin (`pytest.mark.anyio`). Adding an explicit `pytest.ini` with `asyncio_mode = "auto"` and `anyio_backends = asyncio` would make the test suite less fragile to pytest-asyncio version changes.

---

## Assumptions

- The service runs as a **single ECS task instance** (as stated — no shared state issues with the `asyncio.Semaphore`, which is process-local).
- The **LLM provider** is OpenAI-compatible but self-hosted or proxied — hence using `settings.llm_api_key` and `settings.llm_service_url` rather than the OpenAI SDK directly.
- The **BentoML classifier** is trusted to return well-formed JSON. I validate the outer envelope (`model_version`, `predictions` keys) but don't deep-validate the probability distribution values. A malformed classifier response returns a degraded fallback.
- **No distributed tracing** (OpenTelemetry, AWS X-Ray) was added — structured logs with `request_id` are sufficient for the assessed incident scenarios, and adding a tracing agent would require infra changes (OTEL collector sidecar, X-Ray daemon) that are outside the scope of the gateway code change.
- The `jwt_secret` / `jwt_algorithm` in config are **not wired** anywhere currently and I left them alone pending topology clarification (see deprioritization in `readiness_review.md`).
