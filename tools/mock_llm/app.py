"""Tiny mock of the OpenAI chat completions endpoint for local runs (no GPU).

Picks a canned JSON answer by keyword-matching the log in the user message.
"""

from __future__ import annotations

import json
import time

from fastapi import FastAPI, Request

app = FastAPI(title="mock-llm")

RULES = [
    # most specific first: missing-file logs often also say "timeout"
    (("sensor has timed out", "no such file", "nosuchkey", "0 rows read"), "upstream_file_missing",
     "The expected upstream file for the date partition never landed.",
     "Confirm the path/partition, check the upstream export job, and re-run once the file arrives."),
    (("does not exist", "unknown column", "cannot cast"), "schema_drift",
     "Source file has a column (machine_state_cd) that the target staging table does not have; upstream renamed a field.",
     "Diff source vs target schema, update the staging DDL/model or pin the previous extract, then re-run the partition."),
    (("not_null", "not-null", "null value"), "null_primary_key",
     "Rows from the source arrived with an empty primary/business key.",
     "Quarantine null-key rows to a reject table, load valid rows, and open a data-quality ticket with the source owner."),
    (("timeout of", "statement timeout", "timed out waiting for"), "timeout",
     "The warehouse query exceeded its statement timeout, likely an unbounded scan on an undersized warehouse.",
     "Check warehouse load and locks, add a partition filter or scale the warehouse, and retry once."),
    (("password expired", "permission denied", "access denied", "login failed"), "permission_denied",
     "The service account's credential expired, so the source rejected the login.",
     "Rotate the service account password in the secret store, update the linked service, and re-run."),
    (("duplicate key", "uniqueviolation"), "duplicate_load",
     "The batch was re-run after a partial commit, so the insert hit existing keys (non-idempotent load).",
     "Delete the duplicated batch rows, switch to MERGE/upsert on the key, and limit scheduler concurrency to 1."),
]


def _answer(user_text: str) -> dict:
    log = user_text.lower()
    if "<<<begin_log>>>" in log:
        log = log.split("<<<begin_log>>>", 1)[1]
    for keywords, entry, cause, fix in RULES:
        if any(k in log for k in keywords):
            return {"root_cause": cause, "suggested_fix": fix, "confidence": "high",
                    "matched_runbook_entry": entry}
    return {"root_cause": "The log does not match any known failure pattern.",
            "suggested_fix": "Escalate to on-call for manual review.",
            "confidence": "low", "matched_runbook_entry": None}


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/v1/models")
def models() -> dict:
    return {"object": "list", "data": [{"id": "mock-model", "object": "model"}]}


@app.post("/v1/chat/completions")
async def chat(request: Request) -> dict:
    body = await request.json()
    user = next((m.get("content", "") for m in reversed(body.get("messages", []))
                 if m.get("role") == "user"), "")
    content = json.dumps(_answer(user))
    return {
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.get("model", "mock-model"),
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
