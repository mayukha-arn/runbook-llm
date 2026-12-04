from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import Settings, get_settings
from app.llm import LLMError

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"


class FakeBackend:
    """Returns queued replies; an Exception instance in the queue is raised."""

    name = "fake"

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        reply = self.replies.pop(0) if self.replies else self.replies_last
        if isinstance(reply, Exception):
            raise reply
        return reply

    replies_last = ""


def good_reply(entry="timeout", confidence="high") -> str:
    return json.dumps({
        "root_cause": "Warehouse statement timeout.",
        "suggested_fix": "Add a partition filter and retry.",
        "confidence": confidence,
        "matched_runbook_entry": entry,
    })


@pytest.fixture
def make_client(monkeypatch):
    def _make(replies, api_token=None, slack_url=None):
        settings = Settings(api_token=api_token, slack_webhook_url=slack_url)
        backend = FakeBackend(replies)
        main.app.dependency_overrides[get_settings] = lambda: settings
        main.app.dependency_overrides[main.get_llm_backend] = lambda: backend
        sent = []
        monkeypatch.setattr(main.slack, "notify", lambda url, job, res: sent.append((url, job, res)) or bool(url))
        client = TestClient(main.app)
        client.backend = backend
        client.slack_sent = sent
        return client

    yield _make
    main.app.dependency_overrides.clear()


def sample(name: str) -> dict:
    return json.loads((SAMPLES / f"{name}.json").read_text())


__all__ = ["FakeBackend", "LLMError", "good_reply", "sample"]
