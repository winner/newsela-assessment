"""Mock LLM provider service (OpenAI-compatible chat completions API).

Simulates an LLM endpoint for local development and testing. Supports
configurable failure modes via environment variables:

    LLM_RATE_LIMIT_RATE=0.2     — probability of returning 429 Too Many Requests
    LLM_ERROR_RATE=0.1          — probability of returning a 500 error
    LLM_LATENCY_MS=200          — base response latency in milliseconds
    LLM_HALLUCINATE=false       — if "true", occasionally return empty question lists
                                  inside an otherwise valid response envelope
    LLM_EMPTY_CHOICES_RATE=0.2  — probability of returning {"choices": []}
                                  (the "well-formed but empty" failure mode)
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

app = FastAPI(title="Mock LLM Provider")

# --- Configuration from env ---
RATE_LIMIT_RATE = float(os.getenv("LLM_RATE_LIMIT_RATE", "0"))
ERROR_RATE = float(os.getenv("LLM_ERROR_RATE", "0"))
LATENCY_MS = int(os.getenv("LLM_LATENCY_MS", "100"))
HALLUCINATE = os.getenv("LLM_HALLUCINATE", "false").lower() == "true"
EMPTY_CHOICES_RATE = float(os.getenv("LLM_EMPTY_CHOICES_RATE", "0"))


# --- Sample quiz questions for realistic responses ---
SAMPLE_QUESTIONS = [
    {
        "question": "What is the main idea of the article?",
        "choices": [
            "To explain a scientific concept",
            "To describe a historical event",
            "To persuade the reader to take action",
            "To entertain with a fictional story",
        ],
        "answer": "To explain a scientific concept",
    },
    {
        "question": "Which detail from the text best supports the author's claim?",
        "choices": [
            "The first paragraph introduces the topic",
            "Scientists conducted experiments over five years",
            "The article includes a photograph",
            "Many students enjoy reading about this topic",
        ],
        "answer": "Scientists conducted experiments over five years",
    },
    {
        "question": "What does the word 'hypothesis' mean as used in the article?",
        "choices": [
            "A proven fact",
            "An educated guess or proposed explanation",
            "A type of experiment",
            "A scientific instrument",
        ],
        "answer": "An educated guess or proposed explanation",
    },
    {
        "question": "According to the article, what happened first?",
        "choices": [
            "Researchers published their findings",
            "The initial observation was made",
            "Funding was approved for the study",
            "A peer review was conducted",
        ],
        "answer": "The initial observation was made",
    },
    {
        "question": "What conclusion can be drawn from the article?",
        "choices": [
            "More research is needed on this topic",
            "The problem has been completely solved",
            "Scientists disagree about the results",
            "The findings only apply to one specific case",
        ],
        "answer": "More research is needed on this topic",
    },
]


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatCompletionRequest(BaseModel):
    model: str = "gpt-4o-mini"
    messages: list[ChatMessage]
    temperature: float = 0.7
    max_tokens: int | None = None


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatCompletionRequest, request: Request):
    """OpenAI-compatible chat completion endpoint."""

    # Simulate latency (with some variance)
    jitter = random.uniform(0.8, 1.5)
    await asyncio.sleep((LATENCY_MS * jitter) / 1000)

    # Simulate rate limiting (429)
    if random.random() < RATE_LIMIT_RATE:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": "2"},
        )

    # Simulate server errors (500)
    if random.random() < ERROR_RATE:
        raise HTTPException(status_code=500, detail="Internal server error (simulated)")

    # Simulate the "well-formed but empty" failure: 200 with no choices
    if random.random() < EMPTY_CHOICES_RATE:
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:12]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": req.model,
            "choices": [],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }

    # Figure out how many questions were requested (parse from user message)
    num_questions = 3
    for msg in req.messages:
        if msg.role == "user" and "exactly" in msg.content.lower():
            for word in msg.content.split():
                if word.isdigit():
                    num_questions = int(word)
                    break

    # Occasionally hallucinate (return empty list)
    if HALLUCINATE and random.random() < 0.3:
        questions = []
    else:
        questions = random.sample(SAMPLE_QUESTIONS, min(num_questions, len(SAMPLE_QUESTIONS)))

    content = json.dumps(questions)
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"
    prompt_tokens = sum(len(m.content.split()) for m in req.messages)
    completion_tokens = len(content.split())

    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": req.model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


@app.get("/healthz")
async def healthz():
    return {"status": "ok"}
