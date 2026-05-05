# Readiness Review

## Gap Analysis

The service passes on the happy path but has meaningful gaps across both dimensions that would hurt on-call response and survivability in production. I've grouped them by category rather than listing every line.

---

### 1. Unstructured (freeform) logging

**Dimension:** Observability

**What:** All log output is f-string interpolation into a single message string. There are no discrete fields — `request_id`, `error_type`, `duration_ms`, `model_version` are buried inside free text.

**Failure mode:** During an incident you can't run a CloudWatch Insights query like `filter event = "classifier_timeout" | stats count() by model_version`; the only option is regex grep, which is slow, fragile, and doesn't aggregate well. Structured log search is effectively unavailable.

---

### 2. No per-request context binding

**Dimension:** Observability

**What:** Each log call is a standalone statement. There's no mechanism to propagate `request_id` automatically to every log line emitted during a request (including from tenacity internals, retries, or background helpers).

**Failure mode:** A multi-step request that hits both classify and LLM paths produces log lines with no shared key. On-call has to manually stitch together events from separate calls, which is error-prone under pressure.

---

### 3. No timeout on LLM calls

**Dimension:** Hardening/Resilience

**What:** `_call_llm` creates an `httpx.AsyncClient` without a timeout. The httpx default is also no timeout. A slow LLM provider can hold a worker open indefinitely.

**Failure mode:** A hung LLM provider at 500 req/sec will exhaust the asyncio event loop's available concurrency in seconds. Every quiz request queues behind the hung ones; the service stops responding and ECS starts failing health checks, causing cascading restarts.

---

### 4. New `AsyncClient` per request (both endpoints)

**Dimension:** Hardening/Resilience

**What:** A fresh `httpx.AsyncClient` is created on every classifier request — and inside `_call_llm` — with no connection pooling. Each request opens a new TCP connection.

**Failure mode:** Under moderate load, the OS runs out of ephemeral ports or the downstream service's connection table fills up. New requests fail with connection errors that look like downstream instability but are actually a client-side resource exhaustion problem.

---

### 5. Retry policy is too narrow

**Dimension:** Hardening/Resilience

**What:** `@retry` only fires on `httpx.HTTPStatusError`. This excludes `httpx.TimeoutException`, `httpx.ConnectError`, and `httpx.RemoteProtocolError` — all common transient network failures. The backoff is also fixed at 1 second with no jitter, and 429 responses ignore the `Retry-After` header entirely.

**Failure mode:** A brief DNS hiccup or TCP reset causes an immediate non-retriable failure for the caller, when a 1–2 s wait would have recovered cleanly. Simultaneously, hammering a rate-limited LLM provider with fixed-interval retries prolongs the outage for everyone.

---

### 6. Classifier degraded fallback is invisible

**Dimension:** Both

**What:** When the classifier fails, the service silently returns `predictions={}` with `model_version="unknown"`. The response is HTTP 200 — callers can't distinguish a degraded response from a valid one.

**Failure mode:** Downstream systems that consume predictions (ranking, recommendation, curriculum matching) silently receive empty predictions and may render bad content or errors for students. No alert fires because there's no metric tracking degraded responses, and the error rate stays at zero.

---

### 7. Trivial health check

**Dimension:** Observability (and Hardening)

**What:** `/healthz` returns `{"status": "ok"}` unconditionally, with no probe of either downstream service.

**Failure mode:** If both the classifier and LLM provider go unreachable, ECS considers the gateway healthy and keeps routing traffic to it. Requests fail silently, but the container is never replaced or removed from the load balancer target group. On-call has no signal until user error reports arrive.

---

### 8. LLM concurrency ceiling declared but never enforced

**Dimension:** Hardening/Resilience

**What:** `config.max_concurrent_llm_calls = 20` exists but is never wired to a semaphore. There is no gate on the number of simultaneous in-flight LLM requests.

**Failure mode:** A brief traffic spike sends 200 parallel LLM requests. The provider rate-limits or queues them, causing a wave of 429s that triggers retries, which cause more 429s. The gateway spends its entire asyncio capacity in retry loops rather than serving new requests.

---

### 9. No LLM output validation beyond JSON parse

**Dimension:** Hardening/Resilience

**What:** After JSON parsing, `questions` is used directly with no schema check. There is also no handling for the "well-formed but empty choices" case — `choices[0]["message"]["content"]` would raise a `KeyError` before the `json.loads` even runs if the choices array is empty and the guard is reached in the wrong order.

**Failure mode:** An LLM provider returning `{"choices": []}` (a documented failure mode in the mock service) hits the existing `if not choices` guard correctly, but an LLM returning malformed JSON objects inside choices — e.g. missing `"message"` key — causes an unhandled 500 with an internal Python exception leaking to the caller.

---

### 10. No model version or request correlation across surfaces

**Dimension:** Observability

**What:** The classifier returns a `model_version` in its response, but it's only logged in `classify_complete`. It's never bound to the log context so it propagates to other events on the same request. There's no connection between which model version served a prediction and any LLM failures on the same or related requests.

**Failure mode:** After a classifier model promotion, accuracy drops. On-call can't write a CloudWatch Insights query to correlate error spikes or degraded fallback events with the new model version, because `model_version` isn't on those log lines. The incident drags on while someone manually cross-references deployment timestamps.

---

### 11. `monitoring/` directory is empty

**Dimension:** Observability

**What:** There are no dashboards, alert rules, log pipeline configs, or trace sampling configs. The service emits text to stdout with no aggregation, alerting, or visualization layer.

**Failure mode:** On-call has no dashboard to look at when paged, no alarms to catch regressions proactively, and no structured log queries ready to run. Every incident starts from scratch.

---

### Pydantic v2 note

`content_ids: list[int] = []` on `ClassifyRequest` would be flagged as a bug in Pydantic v1 — mutable default arguments are shared across instances in plain Python, but Pydantic v1 also had this problem. **In Pydantic v2, this is safe.** Pydantic copies mutable defaults using `__deepcopy__` on each model instantiation, so there's no shared-state issue. The idiomatic `Field(default_factory=list)` is not required here, just conventional. I'm not changing it.

---

## Prioritization Plan

From the gaps above, I'm addressing five. The selection covers both dimensions required by the constraints, includes LLM-specific resilience, and includes at least one item that bridges infrastructure observability with ML/LLM observability.

---

### P1 — Structured logging with per-request context binding

**Dimension:** Observability

**What I'm building:** Replace all f-string log calls with structlog configured to emit JSON. An HTTP middleware binds `request_id` (from `X-Request-ID` header or freshly minted UUID) and `path` to contextvars at request entry. Every log call anywhere in that request's callstack — retries, fallbacks, the LLM inner loop — automatically inherits those fields. After a successful classify call, `model_version` is also bound so it appears on every subsequent log line in that request.

**How I'll know it's working:** Running a CloudWatch Insights query of the form `filter event = "classifier_degraded_fallback" | stats count() by model_version, bin(5m)` returns rows, not an error. Running `filter request_id = "some-uuid"` returns a complete, ordered timeline of everything that happened in that request across both the classify and LLM paths.

---

### P2 — LLM timeout, retry discipline, and concurrency semaphore

**Dimension:** Hardening/Resilience and Observability

**What I'm building:** Shared `AsyncClient` for the LLM provider with a 30 s read timeout and 5 s connect timeout. Replace the `retry_if_exception_type(httpx.HTTPStatusError)` policy with a `retry_if_exception(_should_retry_llm)` predicate that also fires on `TimeoutException`, `ConnectError`, and `RemoteProtocolError`, plus all 429/5xx status codes. Use `wait_exponential(min=1, max=8)` instead of fixed 1 s. Wire `config.max_concurrent_llm_calls` to an `asyncio.Semaphore` acquired inside `_call_llm`. Add a `before_sleep` hook that emits a structured `llm_retry` event with `attempt`, `error_type`, `status_code`, and `sleep_secs`.

**How I'll know it's working:** `CLASSIFIER_FAIL_RATE=0 LLM_ERROR_RATE=0.5 uvicorn ...` — under 50% error rate, the test shows quiz requests succeeding on retry instead of failing immediately. The structured `llm_retry` events are visible in logs with correct attempt numbers. The test `test_llm_retries_on_server_error_and_succeeds` confirms exactly 3 upstream calls on a simulated 2-failure pattern.

---

### P3 — Shared `AsyncClient` with connection pooling for the classifier

**Dimension:** Hardening/Resilience

**What I'm building:** Create one `_classifier_client` and one `_llm_client` in a FastAPI lifespan handler (startup/shutdown hooks), reused across all requests. Classifier timeout set to 10 s read (down from 60 s), 5 s connect. This also moves away from spinning up a new client per request in the classify endpoint.

**How I'll know it's working:** Under `wrk`/`locust` load test at ~100 req/s, connection error rate drops to near-zero and latency P99 doesn't climb linearly with concurrency. The 10 s timeout means ECS health check cycles are bounded — a hung classifier can't hold the gateway worker beyond that window.

---

### P4 — Meaningful health check

**Dimension:** Hardening/Resilience and Observability

**What I'm building:** Replace the unconditional `{"status": "ok"}` with an active probe of `/healthz` on both downstream services (3 s timeout). Response body includes per-service status: `{"status": "degraded", "checks": {"classifier": "timeout", "llm": "ok"}}`. The HTTP status code stays 200 in both cases — returning 503 would cause ECS to decommission a task that is itself healthy when only a downstream is down. The `gateway_degraded` structured log event becomes the CloudWatch alarm signal.

**How I'll know it's working:** With `CLASSIFIER_FAIL_RATE=1.0`, the health endpoint returns `status: "degraded"` with `classifier: "..."` while `llm: "ok"`. A CloudWatch Metric Filter on `event = "gateway_degraded"` triggers an alarm within one evaluation period. The ECS task is not recycled.

---

### P5 — Classifier degraded fallback instrumentation + cross-surface correlation

**Dimension:** Both — this is the integration item required by constraint 3

**What I'm building:** The `_classifier_degraded_response` helper emits a structured `classifier_degraded_fallback` event. The classifier's `model_version` is bound to contextvars immediately after a successful classify call, so if any downstream LLM work happens in the same request context (or a correlated one), the model version shows up there too. The `ClassifyResponse` model gains a `degraded: bool = False` field so callers have a machine-readable signal rather than inferring degradation from empty predictions.

**How I'll know it's working:** A CloudWatch Insights query `filter event = "classifier_degraded_fallback" | stats count() by bin(1m)` returns a spike during a simulated classifier outage. A separate query shows that `classify_complete` log lines carry `model_version` and that after a model promotion, the new version string appears immediately across all request logs without a deploy. `test_classify_timeout_returns_degraded_not_500` and `test_classify_upstream_500_returns_degraded` both pass.

---

### Explicitly deprioritizing — gateway scope

**Input size ceiling on `article_text`:** There's no `max_length` validation on the text fields. This is a real gap, but at 500 req/sec with a 99.9% SLA, synchronously computing text length and rejecting requests adds latency to the hot path for all callers, not just misbehaving ones. More importantly, AWS API Gateway supports built-in request body size limits (10 MB default) and can be tuned without code changes. The correct mitigation lives one layer up, not in the gateway code, and deploying it there costs nothing operationally. I'd add it if the team isn't using API Gateway in front of this service, but that's worth confirming before writing code.

**JWT auth middleware:** `jwt_secret` and `jwt_algorithm` are present in `config.py` but the service has no auth middleware. Adding it to a single-instance ECS topology without knowing the full topology (ALB rules, Cognito JWT authorizer, VPC-internal vs public) risks double-auth overhead or breaking callers that already handle auth upstream. In a 99.9% SLA context, an incorrectly-wired auth layer is a higher-risk deploy than the current no-auth state. I'd wire it after confirming the existing auth architecture with the team.
