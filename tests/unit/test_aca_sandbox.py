"""The Azure sandbox path: AcaSandbox ↔ the sandbox API, with ARM and the job mocked."""

from __future__ import annotations

import base64
import gzip
import io
import json
import tarfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from fakes import FakeSandbox, ScriptedLLM, make_engine_for
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import Target, TargetRegistry
from proofline.runner.aca import AcaSandbox, pack
from proofline.runner.sandbox import SandboxRequest
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App

JUNIT = '<testsuite><testcase classname="us08.test_a" name="test_tc001_x"/></testsuite>'
TARGET = Target(name="shoplite", owner="me", base_url="http://shoplite", test_env=True)


@pytest.fixture
async def api(tmp_path: Path, repo_root: Path) -> AsyncIterator[tuple[Any, App]]:
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(_env_file=None, remote_sandbox_token=SecretStr("sbx"))
    state = App(
        settings,
        repo,
        registry,
        make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox()),
    )
    app = create_app(state)
    async with app.router.lifespan_context(app):
        yield app, state
    await repo.engine.dispose()


class FakeArmToken:
    async def get_token(self, scope: str) -> Any:
        return type("T", (), {"token": "arm-token"})()


def make_transport(asgi: Any, started: list[dict[str, Any]]) -> httpx.AsyncBaseTransport:
    """Routes API calls to the ASGI app; plays ARM, and the job itself, on /start."""
    inner = httpx.ASGITransport(app=asgi)

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.host == "management.azure.com":
                assert request.headers["authorization"] == "Bearer arm-token"
                body = json.loads(request.content)
                started.append(body)
                env = {e["name"]: e["value"] for e in body["containers"][0]["env"]}
                # The job: fetch the suite with its one-off token, post a result.
                async with httpx.AsyncClient(transport=inner, base_url="http://api") as job:
                    suite = await job.get(
                        env["PROOFLINE_SUITE_URL"].removeprefix("http://api"),
                        headers={"X-Proofline-Runner": env["PROOFLINE_RUNNER_TOKEN"]},
                    )
                    assert suite.status_code == 200
                    with tarfile.open(fileobj=io.BytesIO(suite.content), mode="r:gz") as tar:
                        names = tar.getnames()
                    assert names == ["us08/test_a.py"]
                    posted = await job.post(
                        env["PROOFLINE_RESULT_URL"].removeprefix("http://api"),
                        headers={"X-Proofline-Runner": env["PROOFLINE_RUNNER_TOKEN"]},
                        json={"exit_code": 0, "junit_xml": JUNIT, "log": "1 passed"},
                    )
                    assert posted.status_code == 204
                    again = await job.post(
                        env["PROOFLINE_RESULT_URL"].removeprefix("http://api"),
                        headers={"X-Proofline-Runner": env["PROOFLINE_RUNNER_TOKEN"]},
                        json={"exit_code": 1},
                    )
                    assert again.status_code == 409  # one result per job
                return httpx.Response(202, json={})
            return await inner.handle_async_request(request)

    return Transport()


async def test_aca_sandbox_round_trip(api: tuple[Any, App], tmp_path: Path) -> None:
    asgi, _state = api
    started: list[dict[str, Any]] = []
    http = httpx.AsyncClient(transport=make_transport(asgi, started))
    sandbox = AcaSandbox(
        api_url="http://api",
        sandbox_token="sbx",
        job_id="/subscriptions/s/resourceGroups/g/providers/Microsoft.App/jobs/runner",
        image="acr.io/runner:1",
        http=http,
        arm_token=FakeArmToken(),
        poll_s=0.01,
    )
    tests = tmp_path / "suite" / "us08"
    tests.mkdir(parents=True)
    (tests / "test_a.py").write_text("def test_tc001_x():\n    pass\n")
    request = SandboxRequest(
        tests_dir=tmp_path / "suite",
        artifacts_dir=tmp_path / "art",
        target=TARGET,
        select=["us08/test_a.py::test_tc001_x"],
    )
    result = await sandbox(request)
    assert result.summary.passed == 1
    assert result.exit_code == 0
    env = {e["name"]: e["value"] for e in started[0]["containers"][0]["env"]}
    assert env["PROOFLINE_ALLOWED_HOSTS"] == "shoplite:80"
    assert json.loads(env["PROOFLINE_PYTEST_ARGS"])[-1] == "us08/test_a.py::test_tc001_x"
    assert started[0]["containers"][0]["command"] == ["python", "/opt/proofline/remote_runner.py"]
    assert (tmp_path / "art" / "junit.xml").read_text() == JUNIT


async def test_sandbox_api_rejects_wrong_tokens(api: tuple[Any, App]) -> None:
    asgi, _ = api
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=asgi), base_url="http://api"
    ) as c:
        suite = base64.b64encode(gzip.compress(b"x")).decode()
        assert (
            await c.post("/api/sandbox/jobs", json={"label": "l", "suite_b64": suite})
        ).status_code == 401
        r = await c.post(
            "/api/sandbox/jobs",
            headers={"Authorization": "Bearer sbx"},
            json={"label": "l", "suite_b64": suite},
        )
        job = r.json()
        bad = await c.get(
            f"/api/sandbox/jobs/{job['job_id']}/suite", headers={"X-Proofline-Runner": "nope"}
        )
        assert bad.status_code == 401
        api_token = await c.get(
            f"/api/sandbox/jobs/{job['job_id']}", headers={"Authorization": "Bearer other"}
        )
        assert api_token.status_code == 401
        big = base64.b64encode(b"x" * (2 * 1024 * 1024 + 1)).decode()
        too_big = await c.post(
            "/api/sandbox/jobs",
            headers={"Authorization": "Bearer sbx"},
            json={"label": "l", "suite_b64": big},
        )
        assert too_big.status_code == 413


def test_pack_includes_only_python_files(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "test_x.py").write_text("x")
    (tmp_path / "a" / "notes.txt").write_text("x")
    with tarfile.open(fileobj=io.BytesIO(pack(tmp_path)), mode="r:gz") as tar:
        names = tar.getnames()
    assert names == ["a/test_x.py"]


async def test_default_credential_is_the_sync_one_run_in_a_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from types import SimpleNamespace

    import azure.identity

    from proofline.runner.aca import AcaSandbox

    threads: list[str] = []

    class SyncCredential:
        def get_token(self, scope: str) -> SimpleNamespace:
            threads.append(threading.current_thread().name)
            assert scope == "https://management.azure.com/.default"
            return SimpleNamespace(token="arm-token")

    monkeypatch.setattr(azure.identity, "DefaultAzureCredential", SyncCredential)
    sandbox = AcaSandbox(api_url="http://api", sandbox_token="t", job_id="/j", image="i")
    assert await sandbox._arm_bearer() == "arm-token"
    assert threads == [threads[0]]
    assert threads[0] != threading.main_thread().name


def _sandbox(handler: Any) -> AcaSandbox:
    return AcaSandbox(
        api_url="http://api",
        sandbox_token="sbx",
        job_id="/jobs/runner",
        image="i",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        arm_token=FakeArmToken(),
        poll_s=0,
        retry_s=0,
    )


async def test_one_temporary_error_at_each_step_does_not_lose_the_run(tmp_path: Path) -> None:
    seen: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url.path}"
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 1:
            if request.method == "GET":
                raise httpx.ConnectError("restarting", request=request)
            return httpx.Response(500)
        if key == "POST /api/sandbox/jobs":
            return httpx.Response(201, json={"job_id": "j", "runner_token": "t"})
        if key == "POST /jobs/runner/start":
            return httpx.Response(202, json={})
        return httpx.Response(
            200, json={"status": "done", "result": {"exit_code": 0, "junit_xml": JUNIT}}
        )

    (tmp_path / "suite").mkdir()
    result = await _sandbox(handler)(
        SandboxRequest(tests_dir=tmp_path / "suite", artifacts_dir=tmp_path / "art", target=TARGET)
    )
    assert result.summary.passed == 1
    assert set(seen.values()) == {2}


@pytest.mark.parametrize(("code", "calls"), [(403, 1), (503, 5)])
async def test_a_refusal_is_final_and_retries_are_bounded(code: int, calls: int) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(code)

    with pytest.raises(httpx.HTTPStatusError):
        await _sandbox(handler)._send("POST", "http://api/x")
    assert len(seen) == calls


def _runner(repo_root: Path) -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "remote_runner", repo_root / "runner" / "remote_runner.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.RETRY_S = 0
    return module


def test_the_job_posts_its_result_again_and_accepts_already_stored(
    monkeypatch: pytest.MonkeyPatch, repo_root: Path
) -> None:
    import urllib.error

    runner = _runner(repo_root)
    monkeypatch.setenv("PROOFLINE_RUNNER_TOKEN", "t")
    codes = [502, 409]

    def urlopen(request: Any, timeout: int) -> Any:
        raise urllib.error.HTTPError(request.full_url, codes.pop(0), "x", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(runner.urllib.request, "urlopen", urlopen)
    assert runner._request("http://api/result", b"{}") == b""
    assert codes == []

    codes[:] = [409]  # the first answer: another execution has already finished
    with pytest.raises(urllib.error.HTTPError):
        runner._request("http://api/result", b"{}")
