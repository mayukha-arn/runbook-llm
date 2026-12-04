"""Optional Slack notification via incoming webhook. Never raises."""

from __future__ import annotations

import logging

import httpx

from app.models import TriageResponse

log = logging.getLogger(__name__)


def format_message(job_name: str, result: TriageResponse) -> str:
    marker = ":rotating_light: *ESCALATE*" if result.escalate else ":white_check_mark: auto-triaged"
    entry = result.matched_runbook_entry or "none"
    return (
        f"{marker} | *{job_name}*\n"
        f"*Root cause:* {result.root_cause}\n"
        f"*Fix:* {result.suggested_fix}\n"
        f"*Confidence:* {result.confidence} | *Runbook:* {entry}"
    )


def notify(webhook_url: str | None, job_name: str, result: TriageResponse) -> bool:
    if not webhook_url:
        return False
    try:
        resp = httpx.post(webhook_url, json={"text": format_message(job_name, result)}, timeout=5.0)
        if resp.status_code >= 400:
            log.warning("Slack webhook returned HTTP %s", resp.status_code)
            return False
        return True
    except Exception as exc:  # noqa: BLE001 - Slack must never break the API
        log.warning("Slack notification failed: %s", type(exc).__name__)
        return False
