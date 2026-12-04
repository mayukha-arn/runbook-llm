# runbook-llm: Pipeline Failure Triage on Akash

A small FastAPI service. It takes a failed data-pipeline job's error log and returns a structured triage: root cause,
suggested fix, confidence, the runbook entry it matched, and whether to escalate. Inference runs on an **open model
(Qwen2.5-7B-Instruct) served by vLLM on an Akash Network GPU lease**. The API and the model run in a single Akash
deployment. The optional Slack notification is the only external dependency.

```mermaid
flowchart LR
    A[Failed job log<br/>Airflow / dbt / ADF] -->|POST /triage| B[api<br/>FastAPI, CPU]
    subgraph Akash deployment
      B -->|OpenAI-compatible<br/>http://llm:8000/v1| C[llm<br/>vLLM + Qwen2.5-7B<br/>Akash GPU, internal only]
    end
    C -->|JSON, schema-guided| B
    B -->|validated JSON| D[Caller / scheduler]
    B -.->|optional| E[Slack webhook]
```

## API

### `GET /health`
```json
{"status": "ok", "llm_backend": "openai_compatible"}
```

### `POST /triage`
Needs `Authorization: Bearer <API_TOKEN>` when `API_TOKEN` is set.

Request:
```json
{
  "job_name": "supplier_quality_extract",
  "source_system": "azure_data_factory",
  "error_log": "... Login failed for user 'svc_adf_extract'. Reason: Password expired ..."
}
```
Response:
```json
{
  "root_cause": "The service account's password expired, so SQL Server rejected the login.",
  "suggested_fix": "Rotate svc_adf_extract's password in the secret store, update the linked service, re-run.",
  "confidence": "high",
  "escalate": false,
  "matched_runbook_entry": "permission_denied"
}
```

| status | when |
|---|---|
| 200 | Triage done. If the model's output is invalid twice, the service returns `confidence: "low"` and `escalate: true` instead of failing. |
| 401 | The bearer token is missing or wrong. |
| 422 | Invalid input: missing fields, unknown fields, or `error_log` over 20,000 characters. The input is not echoed back. |
| 502 | The LLM backend is unreachable or returned an error. The response carries a safe, generic message. |

`escalate` is true when confidence is `low` or no runbook entry matches. A runbook id the model makes up counts as
no match.

## How it works

- `runbook.yaml` holds six entries (schema drift, null PK, timeout, permission/expired credentials, duplicate load,
  missing upstream file). All six go into the system prompt.
- The error log is wrapped in markers and labelled **untrusted**. The model is told to ignore instructions inside it
  (`samples/garbage.json` includes such an injection attempt).
- The service asks for JSON only. For vLLM it sends `response_format: {"type": "json_schema", ...}` for guided
  decoding. Output is validated with Pydantic, retried once if malformed, and then falls back to escalate.
- **Backends** (`LLM_BACKEND`):
  - `openai_compatible` (default): any OpenAI-compatible server at `LLM_BASE_URL`, using `LLM_MODEL` and an optional
    `LLM_API_KEY`.
  - `anthropic`: Claude through the Anthropic SDK (`ANTHROPIC_API_KEY`, `CLAUDE_MODEL`, default `claude-sonnet-5-5`).
    Used only to compare locally.
- Slack: if `SLACK_WEBHOOK_URL` is set, a short message is posted with a clear ESCALATE marker. A Slack failure never
  affects the API response.

## Run locally (no GPU)

`docker-compose.yml` runs `api` plus a **mock LLM** (`tools/mock_llm/`) that returns canned JSON:
```bash
docker compose up --build
scripts/demo.sh                      # sends all 7 samples to http://localhost:8000
```
Without Docker:
```bash
uv venv --python 3.12 && uv pip install -r requirements-dev.txt     # or python -m venv + pip
.venv/bin/uvicorn tools.mock_llm.app:app --port 8001 &
LLM_BASE_URL=http://localhost:8001/v1 .venv/bin/uvicorn app.main:app --port 8000 &
scripts/demo.sh
```
`.env.example` lists every environment variable.

## Tests
```bash
.venv/bin/python -m pytest -q
```
The LLM and Slack are mocked. The tests cover health, the happy path, bad input, auth on and off, malformed-output
retry and fallback, escalation, backend selection, SDL validation, secret redaction, and dry-run defaults in the deploy
CLI.

## Compare backends
```bash
LLM_BASE_URL=http://<akash-url-or-mock>/v1 ANTHROPIC_API_KEY=... python scripts/compare_backends.py
```
This prints a table of sample × backend → matched entry, confidence, escalate, and latency. It includes only the
backends that are configured.

## Deploy to Akash

See **[deploy/DEPLOY.md](deploy/DEPLOY.md)**. In short:
1. CI (`.github/workflows/build.yml`) builds `ghcr.io/<owner>/runbook-llm-api:<sha>` with `GITHUB_TOKEN`.
2. `deploy/generate_sdl.py` renders `deploy/deploy.sdl.yaml`. The file pins images and holds secret placeholders only.
3. `deploy/akash.py` (`create` → `bids` → `accept` → `status` → `close`) drives the Akash Console API with a
   managed-wallet API key. Every command that spends money is a dry run unless you pass `--yes`.

## How this maps to IT automation / data-ops support work

**Use case: after-hours failure triage for a manufacturing data team.** A plant's data platform runs nightly loads:
MES line events, ERP work orders, SPC quality aggregates, SCADA tag history, and supplier quality extracts. When one
fails at 2 a.m., the on-call engineer currently opens the scheduler, reads a stack trace, and searches a wiki runbook.
With this service, the scheduler's failure callback posts the log to `/triage`. Known patterns, such as an expired
service-account password or a duplicate batch after a worker restart, come back with a matched runbook entry and
concrete steps. Ambiguous failures are flagged ESCALATE in Slack, so the on-call engineer looks first at what the model
couldn't place. The open model runs on rented GPU capacity the team controls. Logs go to no third-party LLM API. The
only exposure is to the Akash provider that runs the lease.

All sample logs in `samples/` are **fictional**. Hostnames, job names, and IDs are made up.

## Security notes

- `/triage` requires a bearer token when `API_TOKEN` is set. The comparison uses constant-time matching.
  `/health` is open.
- The `llm` service is not exposed publicly. Only `api` can reach it.
- Secrets exist in the repo only as `REPLACE_AT_DEPLOY`. They are filled in memory at deploy time and redacted from
  output. **Env values in an Akash SDL are visible to the provider that runs the lease.** Keep the secrets few
  (`API_TOKEN`, optional `SLACK_WEBHOOK_URL`) and rotate them when you change providers.
- Error logs are treated as untrusted input: size-capped, never echoed back in errors, and wrapped as data in the
  prompt.
- The container runs as non-root from a pinned base image. Python dependencies are pinned. CI actions are pinned to
  commit SHAs and use the minimum `GITHUB_TOKEN` permissions.

## Future work

- **Evaluator pass:** a second model call, or rules, that checks the fix against the runbook before returning
  `high` confidence.
- **Queue-based orchestration:** accept failures from a queue and handle retries and backpressure, instead of
  synchronous HTTP.
- **Lease-health watchdog:** poll `akash.py status` and `/health`, and redeploy automatically on a new provider when a
  lease dies (with a spending cap).
- **Ticket creation:** open a ServiceNow or Jira ticket for escalations, with the triage attached.

## Layout
```
app/            FastAPI app, models, config, Slack, llm/ backends
runbook.yaml    runbook entries (in the system prompt)
samples/        6 fictional failure logs + 1 garbage log
tests/          pytest (LLM + Slack mocked)
tools/mock_llm/ OpenAI-compatible mock for local runs
scripts/        demo.sh, compare_backends.py
deploy/         generate_sdl.py, akash.py, config.yaml, deploy.sdl.yaml, DEPLOY.md
```
