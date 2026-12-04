"""Anthropic backend, for local comparison against the open model only."""

from __future__ import annotations

from app.config import Settings


class AnthropicBackend:
    name = "anthropic"

    def __init__(self, settings: Settings, client=None):
        if client is None:
            if not settings.anthropic_api_key:
                raise ValueError("LLM_BACKEND=anthropic requires ANTHROPIC_API_KEY")
            import anthropic

            client = anthropic.Anthropic(
                api_key=settings.anthropic_api_key, timeout=settings.llm_timeout_seconds
            )
        self._client = client
        self.model = settings.claude_model

    def complete(self, system: str, user: str) -> str:
        from app.llm import LLMError

        try:
            msg = self._client.messages.create(
                model=self.model,
                max_tokens=700,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
        except Exception as exc:  # SDK raises several error types; never leak details
            raise LLMError(f"Anthropic request failed: {type(exc).__name__}") from exc
        return "".join(getattr(b, "text", "") for b in msg.content)
