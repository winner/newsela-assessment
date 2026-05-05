# Incident Walkthrough

## What I'd Want at 3 AM

These are the signals I most want when paged for this service — in rough priority order. They directly drove the instrumentation choices in `app/main.py`.

**1. `request_id` on every log line from the same request**
Without this, reconstructing what happened to a single request means grepping across timestamps and guessing which log lines belong together. With `request_id` bound to contextvars in the middleware, a single Insights query `filter request_id = "..."` gives a complete, ordered timeline — retries, timeouts, fallbacks — in one shot.

**2. `event` as a discrete structured field (not buried in a message string)**
I need to be able to write `filter event = "llm_retry" | stats count() by bin(1m)` and get a time series of retry volume, not a text search. Every named event in the code (`quiz_generation_complete`, `classifier_degraded_fallback`, `llm_timeout`, etc.) becomes a queryable metric via a CloudWatch Metric Filter without any code changes.

**3. `model_version` bound to every log line after classify**
When a model is promoted and something breaks, the blast radius is: "all requests since the promotion." Binding `model_version` to the structlog contextvars immediately after a classifier response means I can write `filter event = "classifier_degraded_fallback" | stats count() by model_version` and see exactly when the new version started producing errors.

**4. `duration_ms` on every endpoint and downstream call**
Latency regressions are the most common production signal that isn't a hard error. `filter path = "/api/v1/generate-quiz" | stats pct(duration_ms, 95) by bin(5m)` gives me P95 latency trend without any APM agent. This is the first chart I'd open on the dashboard.

**5. `llm_retry` events with `attempt`, `error_type`, `status_code`**
LLM retry storms look like normal traffic until suddenly the provider rate-limits everything. Watching `filter event = "llm_retry" | stats count() by error_type, bin(1m)` lets me distinguish "occasional 503 from a flaky provider" (a few retries/minute, auto-recovering) from "429 cascade" (retries climbing every minute — time to back off manually or add circuit breaking).

**6. `gateway_degraded` with per-service breakdown**
The health check probes both downstreams. If the classifier is unreachable, `checks.classifier = "unreachable"` is in the log event. I can tell immediately whether to page the BentoML team or the LLM provider — without SSH-ing into the container.

---

## Incident Walkthrough

**Scenario:** The LLM provider starts returning well-formed 200 responses with empty `choices` arrays at an elevated rate — roughly 20% of quiz generation requests.

At 3 AM, the on-call engineer gets paged by a CloudWatch alarm triggered on the `llm_empty_choices` Metric Filter, which has spiked above its 5-per-minute threshold. The first query is: `filter event = "llm_empty_choices" | stats count() by bin(1m)` — this shows the spike started at 02:47 and is still climbing, ruling out a one-time blip. The `model` field on these events consistently shows `gpt-4o-mini`, so it's the provider's model, not a gateway config issue.

Next: `filter event = "request_complete" and path = "/api/v1/generate-quiz" | stats count(status_code = 502) / count() as error_rate by bin(5m)`. This confirms ~20% of quiz requests are returning 502. Cross-referencing with `filter event = "llm_retry"` shows retry volume is normal — the empty-choices responses come back as HTTP 200 (not a status error), so retries don't fire. That's the key insight: the failure mode bypasses the retry logic entirely and goes straight to the `llm_empty_choices` branch and a 502. The fix is not to retry (the provider is consistently returning empty), but to escalate to the LLM provider's status page and temporarily fail closed with a user-visible message. The engineer opens the LLM provider's status page, confirms a partial outage, and posts an ETA. No code deploy needed — the instrumentation did the triage.

---

## One Non-Obvious Failure Mode

**Silent token inflation degrading latency without triggering error-rate alerts.**

The `quiz_generation_complete` event logs `prompt_tokens`, `completion_tokens`, and `total_tokens` from the LLM usage field. A naive error-rate + 5xx-count setup would miss a failure mode where the LLM starts returning much longer completions — not because anything is broken, but because a model update shifted its generation style toward verbose answers.

Here's what this looks like: `total_tokens` per request creeps from ~350 to ~1800 over a week. Error rate stays at zero. HTTP 200s everywhere. But P95 `duration_ms` on `/api/v1/generate-quiz` climbs from 800 ms to 4 200 ms, breaching the SLA. By the time latency alerts fire, API spend has already doubled and LLM rate limits are being hit more frequently.

The signal that a naive setup misses: `filter event = "quiz_generation_complete" | stats pct(total_tokens, 95) by bin(1h)`. This trend chart would show the creep starting long before latency alarms fire. With `total_tokens` as a structured field, you can set a CloudWatch alarm on the 95th percentile of that metric — something like "P95 total_tokens > 1200 for 30 consecutive minutes" — which catches the regression silently, before users notice slowness and before the billing alarm hits. On-call can then pin the model version (also on the log line) and decide whether to set `max_tokens` in the prompt, adjust the system prompt, or roll back to the previous LLM model version.
