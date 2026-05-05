"""Mock BentoML classifier service for local development and testing.

Simulates the subject-area classification model. Supports configurable failure
modes via environment variables:

    CLASSIFIER_FAIL_RATE=0.3    — probability of returning a 500 error
    CLASSIFIER_LATENCY_MS=2000  — artificial response latency in milliseconds
"""

from __future__ import annotations

import asyncio
import os
import random

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI(title="Mock Classifier Service")

# --- Configuration from env ---
FAIL_RATE = float(os.getenv("CLASSIFIER_FAIL_RATE", "0"))
LATENCY_MS = int(os.getenv("CLASSIFIER_LATENCY_MS", "50"))

# --- Education subject taxonomy ---
SUBJECTS = ["ELA", "Science", "Social Studies", "Math"]


class PredictRequest(BaseModel):
    text: str
    grade_level: int


@app.post("/predict")
async def predict(req: PredictRequest):
    """Return subject-area classification predictions.

    By default returns a plausible probability distribution.  Set
    ``CLASSIFIER_FAIL_RATE`` to a value between 0 and 1 to simulate
    intermittent failures.
    """
    # Simulate latency
    if LATENCY_MS > 0:
        await asyncio.sleep(LATENCY_MS / 1000)

    # Simulate failures
    if random.random() < FAIL_RATE:
        raise HTTPException(status_code=500, detail="Model inference failed (simulated)")

    # Generate a plausible prediction distribution
    raw_scores = [random.random() for _ in SUBJECTS]
    total = sum(raw_scores)
    predictions = {subj: round(score / total, 4) for subj, score in zip(SUBJECTS, raw_scores)}

    # Boost one subject to make predictions look realistic
    top_subject = random.choice(SUBJECTS)
    predictions[top_subject] = round(predictions[top_subject] + 0.4, 4)
    total = sum(predictions.values())
    predictions = {k: round(v / total, 4) for k, v in predictions.items()}

    return {
        "predictions": predictions,
        "model_version": "subject-classifier-v2.1.0",
        "grade_level": req.grade_level,
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "model_loaded": True}
