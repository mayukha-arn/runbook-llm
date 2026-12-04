from __future__ import annotations

import httpx
import pytest

from app import slack
from app.config import Settings
from app.llm import LLMError, get_backend
from app.llm.anthropic_backend import AnthropicBackend
from app.llm.openai_compat import OpenAICompatBackend
from app.models import TriageResponse
from tests.conftest import good_reply, sample


def test_health(make_client):
    c = make_client([])
    r = c.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "llm_backend": "openai_compatible"}


def test_health_open_even_with_token(make_client):
    c = make_client([], api_token="s3cret")
    assert c.get("/health").status_code == 200


def test_happy_path(make_client):
    c = make_client([good_reply("timeout", "high")])
    r = c.post("/triage", json=sample("timeout"))
    assert r.status_code == 200
    body = r.json()
    assert body["matched_runbook_entry"] == "timeout"
    assert body["confidence"] == "high"
    assert body["escalate"] is False
    assert set(body) == {"root_cause", "suggested_fix", "confidence", "escalate", "matched_runbook_entry"}
    # log is wrapped as untrusted data and the runbook is in the system prompt
    system, user = c.backend.calls[0]
    assert "<<<BEGIN_LOG>>>" in user and "UNTRUSTED" in system and "schema_drift" in system


def test_fenced_json_is_accepted(make_client):
    c = make_client(["```json\n" + good_reply("schema_drift") + "\n```"])
    r = c.post("/triage", json=sample("schema_drift"))
    assert r.json()["matched_runbook_entry"] == "schema_drift"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"job_name": "x"},
        {"error_log": "boom"},
        {"job_name": "", "error_log": "boom"},
        {"job_name": "x", "error_log": "a" * 20_001},
        {"job_name": "x", "error_log": "boom", "unexpected": 1},
        {"job_name": 5, "error_log": ["not", "a", "string"]},
    ],
)
def test_bad_input(make_client, payload):
    c = make_client([good_reply()])
    r = c.post("/triage", json=payload)
    assert r.status_code == 422
    assert "a" * 100 not in r.text  # oversized input is not echoed back
    assert c.backend.calls == []


def test_non_json_body(make_client):
    c = make_client([good_reply()])
    r = c.post("/triage", content="not json", headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_auth_required_when_token_set(make_client):
    c = make_client([good_reply(), good_reply()], api_token="s3cret")
    assert c.post("/triage", json=sample("timeout")).status_code == 401
    bad = c.post("/triage", json=sample("timeout"), headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401
    ok = c.post("/triage", json=sample("timeout"), headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200


def test_auth_off_when_token_unset(make_client):
    c = make_client([good_reply()])
    assert c.post("/triage", json=sample("timeout")).status_code == 200


def test_malformed_then_valid_retries_once(make_client):
    c = make_client(["I think it's a timeout!", good_reply("timeout")])
    r = c.post("/triage", json=sample("timeout"))
    assert r.status_code == 200
    assert r.json()["matched_runbook_entry"] == "timeout"
    assert len(c.backend.calls) == 2


def test_malformed_twice_falls_back(make_client):
    c = make_client(["nope", '{"root_cause": "x"}'])
    r = c.post("/triage", json=sample("timeout"))
    assert r.status_code == 200
    body = r.json()
    assert body["escalate"] is True and body["confidence"] == "low"
    assert body["matched_runbook_entry"] is None
    assert len(c.backend.calls) == 2


def test_escalate_on_low_confidence(make_client):
    c = make_client([good_reply("timeout", "low")])
    body = c.post("/triage", json=sample("timeout")).json()
    assert body["escalate"] is True and body["matched_runbook_entry"] == "timeout"


def test_escalate_on_no_match(make_client):
    c = make_client([good_reply(None, "medium")])
    body = c.post("/triage", json=sample("garbage")).json()
    assert body["escalate"] is True and body["matched_runbook_entry"] is None


def test_hallucinated_runbook_id_treated_as_no_match(make_client):
    c = make_client([good_reply("made_up_entry", "high")])
    body = c.post("/triage", json=sample("timeout")).json()
    assert body["matched_runbook_entry"] is None and body["escalate"] is True


def test_llm_failure_returns_502_safe_message(make_client):
    c = make_client([LLMError("connect to http://10.0.0.5:8000 refused, key=abc")])
    r = c.post("/triage", json=sample("timeout"))
    assert r.status_code == 502
    assert "10.0.0.5" not in r.text and "key=abc" not in r.text


def test_slack_called_with_result(make_client):
    c = make_client([good_reply()], slack_url="https://hooks.example/x")
    c.post("/triage", json=sample("timeout"))
    assert len(c.slack_sent) == 1 and c.slack_sent[0][1] == "quality_spc_hourly_agg"


# --- Slack module ----------------------------------------------------------

RESULT = TriageResponse(root_cause="rc", suggested_fix="fix", confidence="low",
                        escalate=True, matched_runbook_entry=None)


def test_slack_skipped_when_unset(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("should not post"))
    assert slack.notify(None, "job", RESULT) is False


def test_slack_failure_never_raises(monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "post", boom)
    assert slack.notify("https://hooks.example/x", "job", RESULT) is False


def test_slack_message_has_escalate_marker():
    msg = slack.format_message("job_a", RESULT)
    assert "ESCALATE" in msg and "job_a" in msg and "low" in msg


# --- Backend selection ------------------------------------------------------

def test_backend_selection_openai_default():
    assert isinstance(get_backend(Settings()), OpenAICompatBackend)


def test_backend_selection_anthropic():
    assert isinstance(get_backend(Settings(llm_backend="anthropic", anthropic_api_key="k")), AnthropicBackend)


def test_backend_anthropic_requires_key():
    with pytest.raises(ValueError):
        get_backend(Settings(llm_backend="anthropic"))


def test_backend_unknown():
    with pytest.raises(ValueError):
        get_backend(Settings(llm_backend="bogus"))


def test_openai_compat_sends_json_schema_and_parses():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        import json as _j
        seen["body"] = _j.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": good_reply()}}]})

    settings = Settings(llm_base_url="http://llm:8000/v1", llm_api_key="k")
    client = httpx.Client(transport=httpx.MockTransport(handler),
                          headers={"Authorization": "Bearer k"})
    b = OpenAICompatBackend(settings, client=client)
    assert b.complete("sys", "usr") == good_reply()
    assert seen["url"] == "http://llm:8000/v1/chat/completions"
    assert seen["body"]["response_format"]["type"] == "json_schema"
    assert seen["body"]["model"] == "Qwen/Qwen2.5-7B-Instruct"


def test_openai_compat_http_error_raises_llmerror():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(LLMError):
        OpenAICompatBackend(Settings(), client=client).complete("s", "u")


def test_anthropic_backend_uses_client():
    class Block:
        text = good_reply()

    class Msgs:
        def create(self, **kw):
            assert kw["model"] == "claude-sonnet-5-5"
            return type("M", (), {"content": [Block()]})()

    fake = type("C", (), {"messages": Msgs()})()
    b = AnthropicBackend(Settings(llm_backend="anthropic"), client=fake)
    assert b.complete("s", "u") == good_reply()
