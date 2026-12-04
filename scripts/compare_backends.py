#!/usr/bin/env python3
"""Run every sample through each configured backend and print a comparison table.

Backends are included when configured:
  openai_compatible  needs LLM_BASE_URL reachable (e.g. vLLM on Akash, or the local mock)
  anthropic          needs ANTHROPIC_API_KEY
Usage: python scripts/compare_backends.py [--only openai_compatible|anthropic]
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.llm import LLMError, get_backend, triage  # noqa: E402
from app.models import TriageRequest  # noqa: E402


def configured_backends(only: str | None) -> list[str]:
    names = []
    if only in (None, "openai_compatible") and os.environ.get("LLM_BASE_URL"):
        names.append("openai_compatible")
    if only in (None, "anthropic") and os.environ.get("ANTHROPIC_API_KEY"):
        names.append("anthropic")
    return names


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["openai_compatible", "anthropic"])
    args = ap.parse_args()

    base = Settings.from_env()
    names = configured_backends(args.only)
    if not names:
        print("No backend configured. Set LLM_BASE_URL and/or ANTHROPIC_API_KEY.", file=sys.stderr)
        return 2

    samples = sorted((ROOT / "samples").glob("*.json"))
    rows: list[list[str]] = []
    for name in names:
        backend = get_backend(dataclasses.replace(base, llm_backend=name))
        for path in samples:
            req = TriageRequest.model_validate(json.loads(path.read_text()))
            t0 = time.monotonic()
            try:
                r = triage(req, backend, base.runbook_path)
                cells = [r.matched_runbook_entry or "-", r.confidence, "Y" if r.escalate else "n"]
            except LLMError as exc:
                cells = ["ERROR", str(exc)[:30], "-"]
            rows.append([path.stem, name, *cells, f"{time.monotonic() - t0:.1f}s"])

    header = ["sample", "backend", "matched_entry", "confidence", "escalate", "latency"]
    widths = [max(len(str(x)) for x in col) for col in zip(header, *rows)]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*header))
    print(fmt.format(*["-" * w for w in widths]))
    for row in sorted(rows):
        print(fmt.format(*row))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
