"""Request and response models for the EduContent AI service."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field, model_validator


# ---------------------------------------------------------------------------
# Classify endpoint
# ---------------------------------------------------------------------------


class ClassifyRequest(BaseModel):
    """Request to classify educational content by subject area."""

    article_text: str = Field(
        ...,
        min_length=10,
        description="The article body text to classify.",
    )
    grade_level: int = Field(
        ...,
        ge=1,
        le=12,
        description="Target grade level (1-12).",
    )
    content_ids: list[int] = []
    """Optional list of internal content IDs to tag with the prediction."""

    @model_validator(mode="before")
    @classmethod
    def coerce_grade_level(cls, values: dict) -> dict:
        """Accept grade_level as string for convenience — many internal
        callers send it as a query-param-style string."""
        gl = values.get("grade_level")
        if isinstance(gl, str) and gl.isdigit():
            values["grade_level"] = int(gl)
        return values


class ClassifyResponse(BaseModel):
    """Classification results from the ML classifier."""

    request_id: str
    predictions: dict[str, Any]
    """Subject-area probability distribution returned by the classifier."""
    model_version: str = "unknown"
    degraded: bool = False
    """True when the classifier was unreachable and predictions are empty."""


# ---------------------------------------------------------------------------
# Quiz generation endpoint
# ---------------------------------------------------------------------------


class QuizRequest(BaseModel):
    """Request to generate quiz questions from article content."""

    article_text: str = Field(
        ...,
        min_length=50,
        description="The source article text for quiz generation.",
    )
    num_questions: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Number of quiz questions to generate.",
    )
    grade_level: int = Field(
        ...,
        ge=1,
        le=12,
        description="Target grade level for question difficulty.",
    )
    include_answers: bool = True
    language: str = "en"


class QuizResponse(BaseModel):
    """Generated quiz questions from the LLM provider."""

    request_id: str
    questions: list[dict[str, Any]]
    model: str
    usage: Optional[dict[str, int]] = None


