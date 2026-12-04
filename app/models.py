"""Request/response schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_LOG_CHARS = 20_000

Confidence = Literal["high", "medium", "low"]


class TriageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    job_name: str = Field(..., min_length=1, max_length=200)
    error_log: str = Field(..., min_length=1, max_length=MAX_LOG_CHARS)
    source_system: str | None = Field(default=None, max_length=100)


class LLMTriage(BaseModel):
    """What the model must return (validated before we trust it)."""

    model_config = ConfigDict(extra="ignore")

    root_cause: str = Field(..., min_length=1, max_length=2000)
    suggested_fix: str = Field(..., min_length=1, max_length=4000)
    confidence: Confidence
    matched_runbook_entry: str | None = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _lower(cls, v: object) -> object:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("matched_runbook_entry", mode="before")
    @classmethod
    def _none_strings(cls, v: object) -> object:
        if isinstance(v, str) and v.strip().lower() in {"", "none", "null", "n/a"}:
            return None
        return v


class TriageResponse(BaseModel):
    root_cause: str
    suggested_fix: str
    confidence: Confidence
    escalate: bool
    matched_runbook_entry: str | None


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"
    llm_backend: str


# JSON schema sent to the LLM for guided decoding.
LLM_OUTPUT_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "root_cause": {"type": "string"},
        "suggested_fix": {"type": "string"},
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "matched_runbook_entry": {"type": ["string", "null"]},
    },
    "required": ["root_cause", "suggested_fix", "confidence", "matched_runbook_entry"],
    "additionalProperties": False,
}
