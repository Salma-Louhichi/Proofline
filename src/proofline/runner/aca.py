"""Run a test batch as an Azure Container Apps Job execution (the cloud sandbox).

The job runs in the *sandbox* Container Apps environment, whose subnet denies
internet egress: it can reach the app under test and the API, nothing else.
Flow: upload the gzipped suite to the API (sandbox token) → start a job
execution through Azure Resource Manager (managed identity) with the target and
a one-off runner token → the job downloads the suite, runs pytest with the same
guard plugin, posts JUnit back → poll the API for the result.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import tarfile
import time
from typing import TYPE_CHECKING, Any

import httpx

from proofline.runner.junit import JUnitError, parse_junit_xml
from proofline.runner.models import RunSummary, SandboxResult

if TYPE_CHECKING:
    from pathlib import Path

    from proofline.runner.sandbox import SandboxRequest

ARM = "https://management.azure.com"
ARM_API = "2024-03-01"
# Worth asking again: throttled, or a fault on the other side. Never a 4xx,
# which says that the request itself is wrong.
TRANSIENT = frozenset({408, 429, 500, 502, 503, 504})
ATTEMPTS = 5  # waits 2, 4, 8 and 16 seconds in between
MAX_WAIT_S = 30.0

log = logging.getLogger(__name__)


def pack(folder: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for path in sorted(folder.rglob("*.py")):
            tar.add(path, arcname=path.relative_to(folder).as_posix())
    return buffer.getvalue()


class AcaSandbox:
    def __init__(
        self,
        *,
        api_url: str,
        sandbox_token: str,
        job_id: str,
        image: str,
        http: httpx.AsyncClient | None = None,
        arm_token: Any = None,
        poll_s: float = 3.0,
        retry_s: float = 2.0,
    ) -> None:
        self.api_url, self.job_id, self.image = api_url.rstrip("/"), job_id, image
        self.headers = {"Authorization": f"Bearer {sandbox_token}"}
        self.http = http or httpx.AsyncClient(timeout=30)
        self._arm_token = arm_token
        self.poll_s, self.retry_s = poll_s, retry_s

    async def _arm_bearer(self) -> str:
        if self._arm_token is None:
            # The synchronous credential uses requests (already installed with
            # azure-core); the async one would need aiohttp just for this call.
            from azure.identity import DefaultAzureCredential

            credential = DefaultAzureCredential()

            class _Threaded:
                async def get_token(self, scope: str) -> Any:
                    return await asyncio.to_thread(credential.get_token, scope)

            self._arm_token = _Threaded()
        token = await self._arm_token.get_token(f"{ARM}/.default")
        return str(token.token)

    async def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """One request, repeated while the fault is temporary: a single 500 from
        Azure must not throw away a run that has already paid for its tests.

        Repeating is safe. A job created twice leaves one unused row, and an
        execution started twice still has one result, the first one posted.
        """
        for attempt in range(1, ATTEMPTS + 1):
            wait = min(self.retry_s * 2 ** (attempt - 1), MAX_WAIT_S)
            try:
                response = await self.http.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                if attempt == ATTEMPTS:
                    raise
                reason = type(exc).__name__
            else:
                if response.status_code not in TRANSIENT or attempt == ATTEMPTS:
                    response.raise_for_status()
                    return response
                reason = str(response.status_code)
                asked = response.headers.get("retry-after", "")
                if asked.isdigit():
                    wait = min(float(asked), MAX_WAIT_S)
            log.warning("sandbox: %s from %s, trying again in %.0fs", reason, method, wait)
            await asyncio.sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def _pytest_args(self, request: SandboxRequest) -> list[str]:
        paths = list(request.select) or ["."]  # relative to the suite; pytest runs inside it
        return [f"--timeout={request.limits.per_test_timeout_s}", *request.pytest_args, *paths]

    async def __call__(self, request: SandboxRequest) -> SandboxResult:
        started = time.monotonic()
        created = await self._send(
            "POST",
            f"{self.api_url}/api/sandbox/jobs",
            headers=self.headers,
            json={
                "label": request.run_id[:120],
                "suite_b64": base64.b64encode(pack(request.tests_dir)).decode(),
            },
        )
        job = created.json()
        env = {
            "TARGET_BASE_URL": request.target.url,
            "PROOFLINE_ALLOWED_HOSTS": request.target.allowlist,
            "PROOFLINE_READ_ONLY": "0" if request.target.test_env else "1",
            "PROOFLINE_SUITE_URL": f"{self.api_url}/api/sandbox/jobs/{job['job_id']}/suite",
            "PROOFLINE_RESULT_URL": f"{self.api_url}/api/sandbox/jobs/{job['job_id']}/result",
            "PROOFLINE_RUNNER_TOKEN": job["runner_token"],
            "PROOFLINE_PYTEST_ARGS": json.dumps(self._pytest_args(request)),
        }
        if request.access:
            env["PROOFLINE_ACCESS"] = request.access
        body = {
            "containers": [
                {
                    "name": "runner",
                    "image": self.image,
                    "command": ["python", "/opt/proofline/remote_runner.py"],
                    "env": [{"name": k, "value": v} for k, v in env.items()],
                    "resources": {"cpu": 1.0, "memory": "2Gi"},
                }
            ]
        }
        await self._send(
            "POST",
            f"{ARM}{self.job_id}/start?api-version={ARM_API}",
            json=body,
            headers={"Authorization": f"Bearer {await self._arm_bearer()}"},
        )

        deadline = started + request.limits.timeout_s + 180  # job start-up takes a while
        result: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            status = await self._send(
                "GET", f"{self.api_url}/api/sandbox/jobs/{job['job_id']}", headers=self.headers
            )
            data = status.json()
            if data["status"] == "done":
                result = data["result"]
                break
            await asyncio.sleep(self.poll_s)
        return self._result(request, result, time.monotonic() - started)

    def _result(
        self, request: SandboxRequest, result: dict[str, Any] | None, duration: float
    ) -> SandboxResult:
        request.artifacts_dir.mkdir(parents=True, exist_ok=True)
        if result is None:
            return SandboxResult(
                run_id=request.run_id,
                exit_code=None,
                timed_out=True,
                artifacts_dir=request.artifacts_dir,
            )
        (request.artifacts_dir / "runner.log").write_text(result.get("log", ""), encoding="utf-8")
        (request.artifacts_dir / "junit.xml").write_text(result.get("junit_xml", ""), "utf-8")
        try:
            cases = parse_junit_xml(result.get("junit_xml") or "<testsuites/>")
        except JUnitError:
            cases = []
        return SandboxResult(
            run_id=request.run_id,
            exit_code=result.get("exit_code"),
            timed_out=bool(result.get("timed_out")),
            cases=cases,
            summary=RunSummary.of(cases, duration),
            artifacts_dir=request.artifacts_dir,
            log_tail=str(result.get("log", ""))[-4000:],
            network_violations=int(result.get("violations", 0)),
        )
