# ML/AI Ops Take-Home Assessment

## Overview

Welcome to the **EduContent AI** ML/AI Ops engineering assessment. EduContent AI is a platform that serves educational content, activities, and tools to help teachers — powered by a mix of traditional ML classifiers and LLM-based generative services.

This is a **single integrated assessment** — not a set of independent sections. You've inherited a production ML/AI service that needs to be hardened *and* instrumented before it goes behind a 99.9% SLA. Those two concerns are treated as one problem: hardening without observability is invisible, and observability without hardening is just watching things fail.

The full task is described in **[`instructions.md`](./instructions.md)**.

**Target time:** ~2 hours

**What we're looking for:**

- **Production-grade thinking, not "it works on my machine"** — does this service survive a bad day?
- **Prioritization across dimensions** — given limited time, which resilience and observability gaps do you address, and in what order?
- **The connection between hardening and observability** — every hardening you add should be visible to an on-call engineer; every log event should buy you debuggability.
- **Honest deprioritization** — what you *don't* do, and why, matters as much as what you do.
- **Cost and operational judgment** — every production choice has a cost (API spend, infrastructure, human rework, on-call burden). Senior prioritization reflects that.
- **Clean, testable Python code.**

**What we're NOT looking for:**

- Perfect code — we'd rather see good judgment with rough edges than polished code that misses the real problems.
- Exhaustive bug lists — we are more interested in *what you would add to harden and instrument this service* than in *what's wrong with it*.
- Completing everything — if you run short on time, write down what you'd do next. Partial solutions with strong reasoning are valued over rushed completeness.

---

## Directory contents

```
mlops_assessment/
├── README.md               ← you are here
├── instructions.md         ← the full task
├── requirements.txt
├── app/                    ← the service you're hardening
├── mock_services/          ← mock classifier + LLM provider (no API keys needed)
├── monitoring/             ← empty by design — add your proposed configs here
└── tests/                  ← starter tests + conftest
```

---

## Setup

```bash
# Recommended: create a virtual environment
python -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
```

**Python version:** 3.10+

No external API keys are required. Mock services are provided for the downstream classifier and LLM provider.

See `instructions.md` for full run commands.

---

## Evaluation

You will be scored on a three-tier scale across seven dimensions:

- **Meets expectations** — Functional solution addressing the obvious issues.
- **Strong** — Addresses root causes, considers system-level implications, demonstrates depth.
- **Exceptional** — Identifies non-obvious issues, proposes architectural solutions, demonstrates staff-level judgment.

Scoring dimensions: gap analysis, prioritization, hardening implementation, observability implementation, integration between the two, proof of work, and pipeline architecture & design judgment.

---

## Submission

Please submit:

1. Your modified/added code files
2. `readiness_review.md`
3. `incident_walkthrough.md`
4. `pipeline_design.md`
5. A brief `NOTES.md` at the top level describing what you completed, what you'd do with more time, and any assumptions you made

Push the directory (with your changes) to a GitHub repository and share the
link back with us. Preserve the directory structure. The repo can be public
or private — if private, share access with your interviewer.

---