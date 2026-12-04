"""OpenAI-compatible chat completions backend (vLLM on Akash by default).

Structured output: vLLM's OpenAI-compatible server supports
`response_format={"type": "json_schema", "json_schema": {"name": ..., "schema": ...}}`
(see https://docs.vllm.ai/en/latest/features/structured_outputs.html, checked 2026-12-04).
The legacy `guided_json` extra field was removed in vLLM v0.12.0, so it is not used.
Set LLM_GUIDED_DECODING=false for servers that reject `response_format`.
"""

from __future__ import annotations

import os

import httpx

from app.config import Settings
from app.models import LLM_OUTPUT_SCHEMA


class OpenAICompatBackend:
    name = "openai_compatible"

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        self.base_url = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_model
        self.guided = os.environ.get("LLM_GUIDED_DECODING", "true").lower() != "false"
        headers = {"Content-Type": "application/json"}
        if settings.llm_api_key:
            headers["Authorization"] = f"Bearer {settings.llm_api_key}"
        self._client = client or httpx.Client(timeout=settings.llm_timeout_seconds, headers=headers)

    def complete(self, system: str, user: str) -> str:
        from app.llm import LLMError  # avoid import cycle

        body: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.1,
            "max_tokens": 700,
        }
        if self.guided:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "triage_result", "schema": LLM_OUTPUT_SCHEMA},
            }
        try:
            resp = self._client.post(f"{self.base_url}/chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise LLMError(f"request to LLM failed: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise LLMError(f"LLM returned HTTP {resp.status_code}")
        try:
            return resp.json()["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("unexpected LLM response shape") from exc
