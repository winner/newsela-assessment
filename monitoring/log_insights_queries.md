# CloudWatch Insights Queries

These are the queries I'd have bookmarked when on-call for this service. All target the `/ecs/educontent-ai` log group. The structured JSON output from structlog means each field is queryable directly — no regex extraction needed.

---

## 1. Full request timeline for a single request_id

Paste a `request_id` from a user report or alert to see the complete ordered timeline of what happened.

```
filter request_id = "REPLACE_WITH_REQUEST_ID"
| fields @timestamp, event, status_code, duration_ms, model_version, error, error_type, attempt
| sort @timestamp asc
```

---

## 2. LLM retry volume and error breakdown (last 30 min)

Is the retry rate climbing? What error types are causing them?

```
filter event = "llm_retry"
| stats count() as retries by error_type, status_code, bin(1m)
| sort bin(1m) asc
```

---

## 3. Classifier degraded fallback rate by model version

After a model promotion, check if the new version is producing more degraded responses than the previous one.

```
filter event = "classifier_degraded_fallback"
| stats count() as fallbacks by model_version, bin(5m)
| sort bin(5m) asc
```

---

## 4. LLM token usage trend (silent cost / latency inflation detection)

P95 total_tokens per 15-minute window. A climbing trend here predicts latency increases before they show up in duration_ms alarms.

```
filter event = "quiz_generation_complete"
| stats pct(total_tokens, 50) as p50_tokens, pct(total_tokens, 95) as p95_tokens, avg(duration_ms) as avg_latency_ms by bin(15m)
| sort bin(15m) asc
```

---

## 5. Error rate by endpoint (last hour)

Quick overview of which endpoint is in trouble and how bad it is.

```
filter event = "request_complete"
| stats count(status_code >= 400) as errors, count() as total, (count(status_code >= 400) / count()) * 100 as error_pct by path, bin(5m)
| sort bin(5m) asc
```

---

## 6. All events during a gateway degraded window

When an alarm fires on `gateway_degraded`, pull everything that happened in the 10 minutes around it.

```
filter @timestamp >= fromMillis(REPLACE_START_MS) and @timestamp <= fromMillis(REPLACE_END_MS)
| filter level in ["warning", "error"]
| fields @timestamp, event, request_id, path, error, error_type, model_version, checks
| sort @timestamp asc
```

---

## 7. Classify latency by model version

After a model promotion, compare P95 classify latency between the old and new model version.

```
filter event = "classify_complete"
| stats pct(duration_ms, 50) as p50, pct(duration_ms, 95) as p95, count() as requests by model_version, bin(15m)
| sort bin(15m) asc
```

---

## 8. LLM empty choices spikes

Detects the "well-formed but empty" provider failure mode. If this is climbing, retries won't help — it's a provider-side partial outage.

```
filter event = "llm_empty_choices"
| stats count() as empty_responses, avg(duration_ms) as avg_latency by model, bin(5m)
| sort bin(5m) asc
```

---

## 9. Health check degraded history

Shows when and how often the gateway was in a degraded state over the past 24 hours.

```
filter event = "gateway_degraded"
| fields @timestamp, checks.classifier, checks.llm
| sort @timestamp asc
```

---

## 10. Top slow requests (investigate latency outliers)

Find the 20 slowest requests in the last hour to identify if there's a pattern (specific endpoint, model version, text length).

```
filter event = "request_complete" and duration_ms > 2000
| fields @timestamp, request_id, path, duration_ms, status_code, model_version
| sort duration_ms desc
| limit 20
```
