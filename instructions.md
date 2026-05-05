# ML/AI Ops Take-Home Assessment — Harden & Instrument

**Time budget: ~2 hours**

---

## Background

You've just inherited the **EduContent AI inference gateway** — a FastAPI
microservice that powers classification and quiz-generation for an educational
content platform.

The service has two endpoints:

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/v1/classify` | Proxies to a traditional ML classifier (BentoML) to predict subject area |
| POST | `/api/v1/generate-quiz` | Calls an LLM provider (OpenAI-compatible) to generate quiz questions from article text |

**The current state:**

- The service runs. It works on the happy path.
- It runs on a containerized cloud deployment (ECS/Fargate). The previous engineer shipped the service with basic stdlib logging and a trivial health check — nothing else. No APM, no LLM tracing, no dashboards, no alert rules. They didn't get to observability before leaving.
- The `monitoring/` directory is empty by design.

**Your job:** Get the service ready for on-call. That means hardening the
code *and* instrumenting it — treated as one integrated problem, not two.
Hardening without observability is invisible. Observability without
hardening is just watching things fail.

**What we're looking for:**

- **Prioritization across dimensions.** The service has both resilience gaps and observability gaps. What would you fix and why?
- **Deprioritization.** What wouldn't you do, and why?
- **Cost and operational awareness.** Every production choice has a cost (API spend, infrastructure, human rework, operational complexity).

**What not to worry about:**

- Exhaustive bug lists.
- Polished code that misses the real problems.
- Completing everything. Partial solutions with strong reasoning beat rushed completeness. If you run short on time, write down what you'd do next and why.

**Dimensions used in this assessment:**

- **Hardening / Resilience** — code-level robustness (timeouts, retries, schema validation, client lifecycle, fallback behavior, error semantics). "Hardening" and "resilience" are used interchangeably throughout this document.
- **Observability** — what the running system tells you (structured logs, metrics, traces, health, model-version binding, correlation across the classifier and LLM surfaces).

When a later task says "cover both dimensions," it means the selection portfolio must include at least one of each.

---

## Setup

```bash
# Create a virtual environment (recommended)
python -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
```

Mock services are provided so you don't need any real API keys:

```bash
# Terminal 1 — mock classifier (port 8001)
uvicorn mock_services.classifier_service:app --port 8001

# Terminal 2 — mock LLM provider (port 8002)
uvicorn mock_services.llm_service:app --port 8002

# Terminal 3 — the service under test (port 8000)
uvicorn app.main:app --port 8000
```

You can toggle failure modes on the mock services via environment variables
set when launching them (see the module docstrings at the top of each file
in `mock_services/` for the full list — e.g.
`CLASSIFIER_FAIL_RATE=0.3 uvicorn mock_services.classifier_service:app --port 8001`,
`LLM_ERROR_RATE=0.1 uvicorn mock_services.llm_service:app --port 8002`).

**Python version:** 3.10+

---

## Tasks

### Task 1 — Readiness review

Create a file called `readiness_review.md` in this directory. Review the
service code (`app/main.py`, `app/models.py`, `app/config.py`) and note
what is missing and or needed to fully productionalize this service. Note the `monitoring/`
directory is empty by design, and part of the review is naming what should
live there.

For each gap, write:

- **What** the gap is (one sentence)
- **Dimension(s)** — Hardening/Resilience, Observability, or both (per the canonical list in **Background → Dimensions used in this assessment**)
- **Failure mode** it exposes in production (one sentence)

Do not write a bug checklist. Think in categories. Some categories are
represented by visible problems in the code or configs; others are
represented by things the system simply does not do yet. We care about
category coverage across dimensions more than raw count.

> **Note:** `app/models.py` intentionally contains at least one pattern that
> is *commonly flagged as a bug* but is actually safe in Pydantic v2. If you
> notice it, note it — how you characterize it is informative either way.

---

### Task 2 — Prioritization plan

In the same `readiness_review.md`, add a section titled **"Prioritization
Plan"**. Of the gaps above, select what you would address first, and
for each write:

- **What you're building** — the specific approach (not the code yet).
  Example shape: *"Add a per-request timeout ceiling and a bounded retry policy with exponential backoff; emit structured events on each retry and on final failure, so on-call can distinguish transient from sustained outages."*
- **Which dimension(s) it addresses** — Hardening/Resilience, Observability, or both (per the canonical list in Background).
- **How you'll know it's working** — what log event, metric, trace, or test would confirm this is doing its job. For a hardening pick, that means surviving the failure mode it was built for; for an observability pick, that means the signal is queryable, structured, and useful to on-call.

**Constraints — your 4-5 selections must satisfy all of these:**

1. **Cover both dimensions named in Background.** Hardening/Resilience *and* Observability. A plan that is 4 hardening changes and 0 observability changes (or vice versa) fails the assessment. Mix the portfolio.
2. **LLM-specific resilience.** At least one selection must address the external LLM provider as a distinct risk surface — retry discipline, timeout, fallback, output validation, or observability on failure paths.
3. **Integration between infrastructure observability and ML/LLM observability.** At least one selection must address the *connection* between the two surfaces. Examples: trace ID propagation, correlated error tracking across the two, model version on every log line, or a metric that links the classifier pipeline to the LLM pipeline so an on-call engineer can tell which side is degrading.

**Deprioritization — gateway scope — the hard part.** End this section with
*"Explicitly deprioritizing — gateway scope"* and name **at least one or two
gaps you are NOT addressing right now**, each with a defense that references
specific scenario constraints (99.9% SLA, 500 req/sec, single-instance
topology) or concrete code/config evidence — not generic "we'll do it when we
need to" reasoning.

> Items deferred here are *gateway* resilience/observability gaps. Pipeline
> scope (retraining, registry, drift monitoring, etc.) is deprioritized
> separately in Task 5 — don't repeat yourself across the two.

---

### Task 3 — Implement

Build the hardening and the instrumentation you planned. You may refactor
`app/main.py` freely, but keep the overall service contract intact (same
endpoints, same request/response models, same config module). New helpers,
dependency-injected clients, service layers, middleware — all fair game if
they serve the plan.

The deliverable is **not** "the bugs are fixed." It is:

> *"This service would survive a bad day in production in ways it would not have before — and an on-call engineer could actually use the instrumentation to triage what's going wrong."*

Your code should:

- **Make hardening visible.** Every retry, fallback, timeout, degraded mode, or rejected input should emit structured, queryable events — not silent recoveries.
- **Be queryable in a structured log search tool.** Structured logs with consistent keys, not freeform strings.
- **Bind model version** (and any other load-bearing identity) into log context so failures are attributable.
- **Have a meaningful health check.** "Returns 200 unconditionally" is not useful for ECS task health.

---

### Task 4 — Prove it works

Two deliverables:

**a) Tests.** Add at least **2** async pytest tests in
`tests/test_service.py`. Each test must exercise **one of your hardening
changes** under the failure mode it was designed to handle. A starter test
is provided to show the pattern.

> **Note:** The existing `conftest.py` will not run as-is against the pinned `httpx` version — fix it before adding tests.

Do **not** write happy-path tests. Each test should demonstrate that your
hardening does what you claimed it would do.

**b) Incident walkthrough.** Create `incident_walkthrough.md` in this
directory. It should have three short sections:

1. **"What I'd want at 3 AM"** — the signals you would most want when
   paged for this service, with one sentence each on why. This list should
   have demonstrably driven your instrumentation choices in Task 3.

2. **"Incident walkthrough"** — pick **one** realistic incident scenario
   (example: *"The LLM provider starts returning well-formed responses with
   empty `choices` arrays at elevated rate"*), and walk through — in one
   paragraph — how an on-call engineer would use your instrumentation and
   hardening to triage it. Name the specific log events, metrics, or traces
   they'd look at, in order.

3. **"One non-obvious failure mode"** — a failure mode your instrumentation
   would detect that a naive logging-and-error-rate setup would miss.
   *Different from section 2:* section 2 is a known incident triaged with
   your tools; this is a class of degradation that wouldn't trigger
   conventional alerts at all (the on-call wouldn't even get paged). One
   paragraph. This is where senior/staff signal lives.

---

### Task 5 — Pipeline design 

Until now you've been hardening what sits **in front of** the model. In this
task you step back and design the pipeline that sits **behind** it.

**Scenario.** The BentoML classifier your gateway proxies to was trained
8 months ago on a snapshot of labeled content. Leadership now wants to refresh
it on a **monthly cadence** — ingesting newly labeled content, retraining,
validating, and promoting to production.

**Platform context.** The gateway runs on AWS (ECS/Fargate). Default to
AWS-native components for the pipeline unless you defend a deviation on
trade-off grounds. Vendor lock-in, managed-vs-self-hosted, and team-size
arguments are fair game; "I prefer GCP" is not.

Create a file called `pipeline_design.md` in this directory. It should be a
**RFC / design document** covering the end-to-end lifecycle: data
ingestion → training → model registry → deployment → monitoring → retraining
trigger.

**Required sections:**

1. **Architecture diagram.** A single diagram showing every component and the
   data/control flow between them. **Mermaid is preferred** (it renders in
   GitHub and is grader-friendly), but any tool is acceptable — paste a link
   or embed an image. The diagram should *close the loop* — production
   monitoring feeds back to a retraining trigger, not a linear DAG ending at
   "deploy."

2. **Component choices.** A table naming the technology you'd pick for each
   of the following, with **one sentence of trade-off justification** per
   choice (cost, operational complexity, team size, vendor lock-in,
   managed-vs-self-hosted — not cargo-cult picks):

   - Orchestration (e.g., Airflow / Prefect / Dagster / SageMaker Pipelines)
   - Experiment tracking (e.g., MLflow / W&B / SageMaker Experiments)
   - Feature handling (feature store vs. in-pipeline transformations)
   - Model registry & artifact storage
   - CI/CD for models (how a new model version gets from training run to production)
   - CI/CD for the gateway service (how a code change to the FastAPI app — like the hardenings you just shipped in Task 3 — gets from a PR to production: pre-merge gates, container build, deploy pipeline, application-code rollback as distinct from model rollback)
   - Serving runtime (build on / replace BentoML)
   - Drift & performance monitoring

3. **Failure modes & mitigations.** At least **3** pipeline-specific failure
   modes — training-serving skew, schema drift, label leakage, silent
   quality regression, stale features, or equivalent — each with a concrete
   mitigation. Generic "the pipeline could fail" doesn't count; name the
   class of failure and how this design catches or prevents it.

4. **Deployment & rollback strategy.** Be specific:

   - The strategy: **shadow / canary / blue-green** (pick one; defend it).
   - **Promotion gates** — what has to be true for a new model version to
     advance from staging → canary → full production?
   - **Rollback triggers** — what specific signals (error rate, drift score,
     canary-vs-control delta) trigger a rollback, and is it automated or
     human-in-the-loop?

5. **Integration with the hardened gateway.** Show how the pipeline connects
   back to the service you instrumented in Task 3. At minimum:

   - **Model version as a shared axis.** A prediction at 3 AM can be traced
     to a specific model version through the gateway logs you built — how
     does the pipeline keep that axis consistent across training, registry,
     and serving so the gateway's `model_version` log field is meaningful?
   - **Canary / shadow traffic shaping.** When a new model version is
     promoted, how does the gateway route a fraction of traffic to it, and
     what gateway-side instrumentation (from Task 3) tells you whether the
     canary is healthy?
   - **Rollback signals.** Where does the on-call engineer see the rollback
     signal, and what does the gateway do when rollback fires (route 100%
     back to previous version, fail closed, etc.)?

6. **Deprioritization — pipeline scope.** Name what you are *not* building
   in v1, with a defense tied to scenario constraints (monthly cadence,
   500 req/sec serving, single-instance topology, 99.9% SLA) or concrete
   evidence — not generic "we'll do it later."

   > Items deferred here are *pipeline* concerns (retraining, registry,
   > drift monitoring, feature store, etc.). Gateway hardening/observability
   > gaps were deprioritized separately in Task 2 — don't repeat yourself.

**What we're looking for** *(quality criteria — not new deliverables)*

- The pipeline reads as a *system with feedback loops*, not a checklist.
- Component choices are defended on **trade-offs**, not popularity.
- The pipeline design and the Task 3 hardening read as **one system** —
  shared `model_version` axis, shared observability surface, rollback
  signals visible on the gateway.
- Deprioritization is a **decision with rationale**, not a to-do list.

**What we're NOT looking for:**

- Encyclopedic completeness. Pick what matters.
- "Use Kubeflow because it's the standard." A defended choice is better
  than a popular one.
- Diagrams with 40 boxes. Clarity beats completeness.

---

## Evaluation criteria

You will be scored on a three-tier scale (Meets / Strong / Exceptional)
across seven dimensions:

| Dimension | What it covers |
|-----------|----------------|
| Gap analysis quality | Did you see real gaps in *both* dimensions, in the right categories? |
| Prioritization judgment | Right selections, constraints satisfied, deprioritization defended |
| Hardening implementation | Does it actually work under the failure modes it targets? |
| Observability implementation | Can an on-call engineer use it to triage? Is it queryable, structured, correlated? |
| Integration between hardening and observability | Do your hardenings emit events? Is infrastructure observability tied to ML/LLM observability in any useful way? |
| Proof of work | Tests prove hardening, walkthrough demonstrates on-call readiness |
| Pipeline architecture & design judgment | Is the pipeline a system with feedback loops? Are component choices defended on trade-offs? Does the design integrate with the hardened gateway? |

---

## Submission

Please submit:

1. Your modified/added code files
2. `readiness_review.md`
3. `incident_walkthrough.md`
4. `pipeline_design.md`
5. A brief `NOTES.md` at the top level with:
   - What you completed vs. what you'd do with more time
   - Any assumptions you made

Push the directory (with your changes) to a GitHub repository and share the
link back with us. Preserve the directory structure. The repo can be public
or private — if private, share access with your interviewer.

---

## Ground rules

- You may use any editor, terminal, or documentation you like.
- You may install additional packages if justified (add them to `requirements.txt`).
- Do not rewrite the service from scratch — we want to see how you work with existing code.
- Mock services are intentionally simple; you should not need to modify them (but you may read them to understand the interface).
- Partial implementations with strong reasoning beat complete implementations with weak reasoning. If you run short on time, leave notes in `readiness_review.md` describing what you would have added and why.
