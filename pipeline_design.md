# Pipeline Design — Monthly Classifier Retraining

## 1. Architecture Diagram

The pipeline is a feedback loop, not a one-way DAG. Production monitoring feeds accuracy signals back into a retraining trigger, and the gateway's `model_version` log field ties the serving layer to the training layer.

```mermaid
flowchart TD
    subgraph Ingestion
        A["S3: Raw labeled content\n(monthly snapshot drop)"]
        B["AWS Glue ETL Job\ntemporal split + validation"]
        A -->|trigger on s3:ObjectCreated| B
    end

    subgraph Training
        C["S3: Train / Val splits\n(serialized sklearn Pipeline)"]
        D["SageMaker Training Job\nsklearn + eval script"]
        E["MLflow Tracking Server\n(ECS + RDS)"]
        B --> C
        C --> D
        D -->|accuracy, F1 per label| E
    end

    subgraph Registry
        F["S3: Model Artifacts\n(full sklearn Pipeline pkl)"]
        G["SageMaker Model Registry\nstaged: Staging → Production"]
        D -->|if accuracy ≥ threshold| F
        F --> G
    end

    subgraph CICD ["CI/CD (model)"]
        H["EventBridge Rule\non registry approval"]
        I["CodePipeline\nbuild BentoML image → ECR"]
        J["ECS Canary Deploy\nALB weighted target group"]
        G -->|manual approval gate| H
        H --> I
        I --> J
    end

    subgraph Serving
        K["BentoML on ECS/Fargate\nclassifier-v{N}"]
        L["EduContent AI Gateway\nhardened FastAPI"]
        J --> K
        K -->|predictions + model_version| L
    end

    subgraph Observability
        M["CloudWatch Logs\nstructured JSON from gateway"]
        N["CloudWatch Metrics\nper model_version dimension"]
        O["Evidently AI\non ECS: drift reports"]
        L -->|structured logs incl. model_version| M
        M -->|Metric Filters| N
        K -->|prediction samples| O
    end

    subgraph Trigger ["Retraining Trigger"]
        P["EventBridge Rule\nmonthly schedule OR\naccuracy alarm breach"]
        N -->|accuracy drop or drift alert| P
        P -->|start Glue ETL| B
    end

    subgraph Rollback
        Q["CodePipeline rollback\nroute 100% → prev version"]
        N -->|canary error delta > 2%| Q
        Q -->|shift ALB weight| J
    end
```

---

## 2. Component Choices

| Component | Choice | Trade-off rationale |
|---|---|---|
| **Orchestration** | Amazon MWAA (Managed Airflow) | Monthly cadence means we run ~12 pipelines per year — Airflow's verbose scheduler overhead is irrelevant. MWAA is fully managed, integrates natively with S3/Glue/SageMaker via existing IAM roles, and the team almost certainly already knows Airflow. SageMaker Pipelines would be simpler but ties every future orchestration decision to SageMaker; MWAA preserves optionality. |
| **Experiment tracking** | MLflow (self-hosted on ECS + RDS Aurora) | Open-source, no per-seat or per-experiment cost, native sklearn/BentoML integration, and the model artifact logging API is stable. W&B is better for teams running dozens of experiments daily; at monthly cadence, the SaaS subscription cost (~$150/user/month) isn't justified. SageMaker Experiments would work but adds another AWS console to context-switch into. |
| **Feature handling** | In-pipeline sklearn transformations (no feature store) | Features are computed from raw article text at training time — TF-IDF, tokenization, grade-level normalization. There's no low-latency feature serving requirement (inference just re-runs the same sklearn Pipeline). A feature store (Feast, SageMaker Feature Store) solves a real-time feature retrieval problem we don't have at monthly cadence. Adding one would add ~$200/month in infra and significant operational complexity for zero throughput benefit. Revisit if we add user-personalization features that need sub-millisecond lookups. |
| **Model registry & artifact storage** | SageMaker Model Registry + S3 | Already on AWS, integrates with CodePipeline approval gates out of the box, supports staged promotion (Staging → Production) with human or automated approvals, and costs nearly nothing. The artifact is a serialized sklearn Pipeline stored in S3 — no model server needed at registry time. |
| **CI/CD for models** | AWS CodePipeline triggered by SageMaker registry approval event | Triggered automatically when a model version moves to "Approved" in the registry. Steps: build BentoML Docker image, push to ECR, run integration tests against the new image, deploy to ECS canary target group. Keeps model CI/CD in the same toolchain as gateway CI/CD. Alternative (GitHub Actions) would work but adds a cross-account credential surface. |
| **CI/CD for the gateway service** | GitHub Actions → ECR → ECS rolling deploy via CodeDeploy | Pre-merge gates: `pytest` (all tests including failure-path), `ruff` lint, `mypy` type check. On merge to main: build container, push to ECR with git SHA tag, update ECS task definition, CodeDeploy rolling update. Application-code rollback (reverting a bad FastAPI change) is handled by re-deploying the previous ECR tag via CodeDeploy — completely separate from model rollback, which routes ALB traffic without changing the gateway container. The two rollback axes must not be conflated. |
| **Serving runtime** | Keep BentoML on ECS/Fargate | The gateway is already adapted to BentoML's HTTP interface. Replacing it would require rewriting the gateway client, revalidating the schema, and re-doing load testing — all risk with no performance gain for a classifier serving at 500 req/sec. The serialized sklearn Pipeline loads fast, memory is predictable, and BentoML's `/healthz` endpoint works well with our health check logic. Revisit if we move to a neural model requiring GPU serving. |
| **Drift & performance monitoring** | Evidently AI (self-hosted on ECS) | Open-source, runs on ECS alongside the serving stack, produces HTML reports and JSON metrics consumable by CloudWatch. SageMaker Model Monitor costs ~$0.018/hour for baseline monitoring jobs — ~$160/month at 24/7, for a monthly-cadence system. Evidently runs on-demand post-inference and costs only the ECS task time (~$2/month). The trade-off is that Evidently requires a bit more setup, but the operational and cost savings are clear at this scale. |

---

## 3. Failure Modes & Mitigations

### Training-serving skew

The classifier is a multi-step sklearn pipeline: text normalization, TF-IDF vectorization, then the classifier head. If the serving artifact is only the classifier head (not the full pipeline), inference text goes through a different normalization path than training. This is the most common cause of accuracy drops that pass offline evaluation but fail in production.

**Mitigation:** Serialize the complete `sklearn.Pipeline` object (all steps, including preprocessing) as the artifact, not just the model weights. The BentoML runner loads and calls `pipeline.predict()`, guaranteeing the same transformation is applied at training and serving. Include a pipeline schema hash in the artifact metadata and verify it on model load; alert if it mismatches the training artifact registered in SageMaker Model Registry.

### Silent quality regression (label-space collapse)

Overall accuracy can stay at 85% while a specific subject label (e.g. "Social Studies") drops from F1=0.82 to F1=0.41 — masked by the majority-class labels holding steady. No hard error fires, no deployment alarm triggers.

**Mitigation:** The CodePipeline promotion gate evaluates per-label F1 (not just overall accuracy). Threshold: all labels must have F1 ≥ 0.75 on the holdout set. The MLflow training script logs per-label F1 as individual metrics. If any label drops below threshold, the CodePipeline step fails and the model stays in Staging. A Slack/SNS notification names the failing label explicitly so the team knows which class degraded and can inspect the training data.

### Data contamination from temporal overlap

Newly labeled content for month N sometimes contains revisions or re-labeling of articles that were in the training set from month N-3. If the ETL job creates train/val splits by random shuffle (not by time), the model can see future labels during training, inflating eval metrics.

**Mitigation:** Enforce a strict temporal split in the Glue ETL job: articles labeled before cutoff date T go to train, articles labeled between T and T+30 days go to validation. The cutoff date is stored as a Glue job parameter and recorded in the model artifact metadata. This is cheap to implement and eliminates an entire class of optimistically-biased eval results that only show up as production regressions.

---

## 4. Deployment & Rollback Strategy

**Strategy: Canary**

Shadow (run both models in parallel) doubles inference cost and adds operational complexity for a service running at 500 req/sec — each request would hit two classifier instances. Blue-green cuts over instantly, which means one bad batch of requests triggers a full manual rollback rather than gradual validation. Canary at 10% gives us real production traffic validation while containing the blast radius to ~50 req/sec on the new version, with automated rollback if the canary metrics fail.

**Promotion gates**

A new model version advances through three stages:

1. *Staging:* Automated integration tests against the new BentoML image using a set of golden inputs (stored in S3). The responses must match expected labels within a tolerance (exact label match on majority class, probability distribution Wasserstein distance < 0.15). If any golden input fails, the CodePipeline step fails.

2. *Canary (10% traffic):* ALB weighted target group routes 10% to the new classifier ECS task. The canary runs for 24 hours minimum. Auto-promotion if, over that window: error rate delta vs baseline < 1%, `classifier_degraded_fallback` events don't increase, and latency P95 delta < 100 ms.

3. *Full production (100%):* ALB weight shifts to 100%. The previous ECS task stays running for 30 minutes before being deregistered (fast rollback window).

**Rollback triggers**

Automated: CodePipeline watches a CloudWatch alarm on the `classifier_degraded_fallback` metric (source: gateway structured logs) and on canary vs baseline error rate delta. If either alarm fires for 5 consecutive minutes during the canary window, CodePipeline shifts the ALB weight back to 100% on the previous version. No human needed — this happens while on-call is being paged.

Human-in-the-loop: Any on-call engineer can trigger a manual rollback from the CodePipeline console or by running `aws ecs update-service` to pin the previous task definition. The gateway routes 100% to the previous model version; the new version ECS task is stopped but not deregistered from the registry (so the failed promotion is traceable).

---

## 5. Integration with the Hardened Gateway

### Model version as a shared axis

SageMaker Model Registry enforces semantic versioning (`subject-classifier-v2.1.0`, `subject-classifier-v2.2.0`, etc.). When a BentoML image is built in CodePipeline, the registry version is baked into an environment variable (`CLASSIFIER_MODEL_VERSION`) on the ECS task definition — not read from the model artifact at runtime. The classifier's `/predict` response always includes `model_version` matching this env var.

The gateway reads `model_version` from each classifier response and immediately calls `structlog.contextvars.bind_contextvars(model_version=model_version)`. From that point forward, every log line in that request — including LLM retry events, errors, and the final `request_complete` line — carries `model_version`. CloudWatch Insights can then run:

```
filter event = "classifier_degraded_fallback"
| stats count() by model_version, bin(5m)
```

and see exactly when `v2.2.0` started producing degraded responses. The axis is consistent from the registry through the artifact, through BentoML's response, through the gateway log, and into the CloudWatch metric dimension.

### Canary traffic shaping

When a new model version is promoted to canary, CodePipeline updates the ALB listener rule to use a weighted target group: 90% to the `classifier-stable` ECS service (running `v2.1.0`), 10% to the `classifier-canary` ECS service (running `v2.2.0`). The gateway itself does not know about the routing split — it sends every request to the classifier URL and trusts the ALB to route it. The `model_version` field in the response tells the gateway (and via its logs, the on-call engineer) which version actually handled the request.

Gateway-side instrumentation tells us the canary is healthy by: the `model_version=subject-classifier-v2.2.0` dimension on `request_complete` events accumulating at ~10% of total request volume, the `classifier_degraded_fallback` rate on that dimension staying at zero, and duration_ms on `classify_complete` events for the new version within acceptable bounds of the stable version.

### Rollback signals

The rollback signal lives in CloudWatch. Two alarms are configured (see `monitoring/cloudwatch_alarms.json`):

1. A Metric Filter on `event = "classifier_degraded_fallback"` grouped by `model_version` — if the new version's degraded rate rises above 2% of its traffic share for 5 consecutive minutes, the alarm fires.

2. A CloudWatch Math expression computing P95 latency delta between the two `model_version` dimensions on `classify_complete` events — if the canary's P95 exceeds the stable's P95 by more than 200 ms for 10 consecutive minutes, the alarm fires.

When either alarm fires, an EventBridge rule invokes a Lambda that calls the CodePipeline rollback API, shifting the ALB weight back to 100% on the previous version. The gateway continues serving; from its perspective, the classifier URL just started returning `model_version: subject-classifier-v2.1.0` on all requests again. No gateway deployment needed.

---

## 6. Deprioritization — Pipeline Scope

**Online feature store:** At monthly retraining cadence on text features only, there's no sub-second feature retrieval requirement. A feature store (Feast, SageMaker Feature Store) solves a real-time personalization problem that doesn't exist in v1. The ~$200/month infra cost and the operational complexity of keeping training and serving features in sync are not justified for a scheduler-triggered batch pipeline. Revisit when the team adds per-student features or switches to online learning.

**Automated label quality pipeline:** Ground truth for the subject-area classifier comes from human reviewers. Building automated label quality checks (disagreement detection, reviewer calibration, label noise estimation) is a real problem but a labeling-team problem, not a pipeline problem. The monthly snapshot drop either has good labels or it doesn't; adding automated quality gates in the ETL job without a feedback loop back to the reviewers just delays training without improving labels. This belongs in a dedicated labeling platform (Scale AI, LabelStudio) before it belongs in the retraining pipeline.

**Multi-region serving:** The gateway runs on ECS/Fargate in a single region. At 500 req/sec and 99.9% SLA, multi-region adds cross-region replication complexity (model artifacts, ALB routing) and ~2x cost. Single-region with ECS auto-scaling and ALB health-based routing achieves 99.9% without the operational overhead. Revisit at 2 000+ req/sec or when geographic latency becomes a product requirement.
