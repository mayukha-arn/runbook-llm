"""Pipeline Failure Triage API."""

from __future__ import annotations

import hmac
import logging

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import slack
from app.config import Settings, get_settings
from app.llm import LLMBackend, LLMError, get_backend, triage
from app.models import HealthResponse, TriageRequest, TriageResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("triage")

app = FastAPI(title="Pipeline Failure Triage", version="0.1.0")

_backend: LLMBackend | None = None


def get_llm_backend(settings: Settings = Depends(get_settings)) -> LLMBackend:
    global _backend
    if _backend is None:
        _backend = get_backend(settings)
    return _backend


def require_token(
    settings: Settings = Depends(get_settings),
    authorization: str | None = Header(default=None),
) -> None:
    if not settings.api_token:
        return
    expected = f"Bearer {settings.api_token}"
    if not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Return field-level errors without echoing the (possibly huge / sensitive) input back.
    errors = [
        {"loc": list(e.get("loc", [])), "msg": e.get("msg", "invalid"), "type": e.get("type")}
        for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.get("/health", response_model=HealthResponse)
def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(llm_backend=settings.llm_backend)


@app.post("/triage", response_model=TriageResponse, dependencies=[Depends(require_token)])
def triage_endpoint(
    req: TriageRequest,
    settings: Settings = Depends(get_settings),
    backend: LLMBackend = Depends(get_llm_backend),
) -> TriageResponse:
    try:
        result = triage(req, backend, settings.runbook_path)
    except LLMError as exc:
        log.error("LLM backend failure for job=%s: %s", req.job_name, exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="LLM backend unavailable; triage could not be completed. Escalate manually.",
        ) from None
    log.info(
        "triaged job=%s confidence=%s escalate=%s entry=%s",
        req.job_name, result.confidence, result.escalate, result.matched_runbook_entry,
    )
    slack.notify(settings.slack_webhook_url, req.job_name, result)
    return result
