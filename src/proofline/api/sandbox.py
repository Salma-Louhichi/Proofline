"""Remote sandbox jobs (Azure): runner-mcp registers a suite, the runner job fetches it
and posts its results. Two kinds of credentials, neither of them the API token:

- ``PROOFLINE_REMOTE_SANDBOX_TOKEN`` (runner-mcp only) to create jobs and read results;
- a one-off runner token per job, stored only as a SHA-256 hash, that allows
  exactly one suite download and one result upload for that job.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import Response
from pydantic import BaseModel, Field

from proofline.wiring import App

MAX_SUITE_BYTES = 2 * 1024 * 1024
MAX_RESULT_CHARS = 5 * 1024 * 1024

router = APIRouter(prefix="/api/sandbox", tags=["sandbox"], include_in_schema=False)


def _app(request: Request) -> App:
    state: App = request.app.state.proofline
    return state


def _sandbox_auth(request: Request, authorization: Annotated[str, Header()] = "") -> App:
    app = _app(request)
    expected = app.settings.remote_sandbox_token
    given = authorization.removeprefix("Bearer ")
    if expected is None or not secrets.compare_digest(
        given.encode(), expected.get_secret_value().encode()
    ):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sandbox token required")
    return app


async def _runner_job(app: App, job_id: str, token: str) -> Any:
    try:
        job = await app.repo.get_sandbox_job(job_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such job") from exc
    digest = hashlib.sha256(token.encode()).hexdigest()
    if not secrets.compare_digest(digest, job.token_sha256):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "runner token required")
    return job


class JobIn(BaseModel):
    label: str = Field(max_length=120)
    suite_b64: str = Field(description="gzipped tar of the tests folder, base64")


class JobOut(BaseModel):
    job_id: str
    runner_token: str


class ResultIn(BaseModel):
    exit_code: int | None
    timed_out: bool = False
    junit_xml: str = Field(default="", max_length=MAX_RESULT_CHARS)
    log: str = Field(default="", max_length=MAX_RESULT_CHARS)
    violations: int = 0


@router.post("/jobs", status_code=status.HTTP_201_CREATED)
async def create_job(body: JobIn, app: Annotated[App, Depends(_sandbox_auth)]) -> JobOut:
    suite = base64.b64decode(body.suite_b64, validate=True)
    if len(suite) > MAX_SUITE_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "suite larger than 2 MB")
    job_id, token = uuid.uuid4().hex, secrets.token_urlsafe(32)
    await app.repo.add_sandbox_job(
        job_id, hashlib.sha256(token.encode()).hexdigest(), body.label, suite
    )
    return JobOut(job_id=job_id, runner_token=token)


@router.get("/jobs/{job_id}")
async def job_status(job_id: str, app: Annotated[App, Depends(_sandbox_auth)]) -> dict[str, Any]:
    try:
        job = await app.repo.get_sandbox_job(job_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such job") from exc
    return {"status": job.status, "result": job.result}


@router.get("/jobs/{job_id}/suite")
async def job_suite(
    job_id: str, request: Request, x_proofline_runner: Annotated[str, Header()] = ""
) -> Response:
    job = await _runner_job(_app(request), job_id, x_proofline_runner)
    if job.status != "pending":
        raise HTTPException(status.HTTP_409_CONFLICT, "job already finished")
    return Response(job.suite, media_type="application/gzip")


@router.post("/jobs/{job_id}/result", status_code=status.HTTP_204_NO_CONTENT)
async def job_result(
    job_id: str,
    body: ResultIn,
    request: Request,
    x_proofline_runner: Annotated[str, Header()] = "",
) -> None:
    app = _app(request)
    await _runner_job(app, job_id, x_proofline_runner)
    if not await app.repo.finish_sandbox_job(job_id, body.model_dump()):
        raise HTTPException(status.HTTP_409_CONFLICT, "result already posted")
