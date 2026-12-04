"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DEFAULT_RUNBOOK = Path(__file__).resolve().parent.parent / "runbook.yaml"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


@dataclass(frozen=True)
class Settings:
    llm_backend: str = "openai_compatible"
    llm_base_url: str = "http://localhost:8000/v1"
    llm_model: str = "Qwen/Qwen2.5-7B-Instruct"
    llm_api_key: str | None = None
    llm_timeout_seconds: float = 60.0
    anthropic_api_key: str | None = None
    claude_model: str = "claude-sonnet-5-5"
    api_token: str | None = field(default=None, repr=False)
    slack_webhook_url: str | None = field(default=None, repr=False)
    runbook_path: Path = DEFAULT_RUNBOOK
    max_log_chars: int = 20_000

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            llm_backend=(_env("LLM_BACKEND", "openai_compatible") or "").lower(),
            llm_base_url=_env("LLM_BASE_URL", "http://localhost:8000/v1"),
            llm_model=_env("LLM_MODEL", "Qwen/Qwen2.5-7B-Instruct"),
            llm_api_key=_env("LLM_API_KEY"),
            llm_timeout_seconds=float(_env("LLM_TIMEOUT_SECONDS", "60")),
            anthropic_api_key=_env("ANTHROPIC_API_KEY"),
            claude_model=_env("CLAUDE_MODEL", "claude-sonnet-5-5"),
            api_token=_env("API_TOKEN"),
            slack_webhook_url=_env("SLACK_WEBHOOK_URL"),
            runbook_path=Path(_env("RUNBOOK_PATH", str(DEFAULT_RUNBOOK))),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
