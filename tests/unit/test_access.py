"""Test access per project (QA 8): sealed at rest, handed only to the sandbox,
and used by every test through the auth_api fixture."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import projects, tenancy
from proofline.config import Settings
from proofline.guardrails.targets import Target
from proofline.runner import sandbox_plugin as sp
from proofline.runner.sandbox import SandboxRequest, build_docker_command
from proofline.sealing import SealingError, seal, unseal
from proofline.storage.models import Project, Run
from proofline.wiring import App

LOGIN = json.dumps({"email": "qa@acme.test", "password": "s3cret-pass"})


def _settings(**values: str) -> Settings:
    return Settings(_env_file=None, **{k: SecretStr(v) for k, v in values.items()})  # type: ignore[arg-type]


def test_sealed_values_open_only_for_their_organization() -> None:
    settings = _settings(session_secret="a" * 40)
    sealed = seal(settings, "hello", org_id="org_a")
    assert "hello" not in sealed
    assert unseal(settings, sealed, org_id="org_a") == "hello"
    with pytest.raises(SealingError, match="cannot be opened"):
        unseal(settings, sealed, org_id="org_b")
    with pytest.raises(SealingError, match="cannot be opened"):
        unseal(_settings(session_secret="b" * 40), sealed, org_id="org_a")
    with pytest.raises(SealingError, match="SECRETS_KEY or"):
        seal(Settings(_env_file=None), "x", org_id="o")
    with pytest.raises(SealingError, match="32 bytes"):
        seal(_settings(secrets_key="c2hvcnQ="), "x", org_id="o")


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"mode": "header"}, "header's value"),
        ({"mode": "login", "login_path": "api/login", "login_body": "{}"}, "starts with /"),
        ({"mode": "login", "login_path": "/login", "login_body": "[1]"}, "JSON object"),
        ({"mode": "header", "header_value": "x", "header_name": "Bad Header"}, "pattern"),
    ],
)
def test_incomplete_access_is_refused(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        projects.TestAccess.model_validate(values)


# -- in the app ------------------------------------------------------------------------


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        app.settings.session_secret = SecretStr("s" * 48)
        yield app


async def test_access_is_saved_sealed_and_never_reaches_the_run_settings(
    state: App, idp: FakeIdP
) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        saved = await client.post(
            "/settings/projects/shoplite-sample/access",
            data={"mode": "login", "login_path": "/api/auth/login", "login_body": LOGIN,
                  "token_field": "access_token", "scheme": "Bearer"},
            headers=SAME,
        )  # fmt: skip
        assert "Test access saved, encrypted" in saved.text
        assert "signs in through your login endpoint" in saved.text
        assert "s3cret-pass" not in saved.text  # never shown back

        with tenancy.system():
            async with state.repo.session() as s:
                project = await s.scalar(select(Project).where(Project.slug == "shoplite-sample"))
        assert project is not None
        assert project.access_mode == "login"
        assert "s3cret-pass" not in (project.access_sealed or "")
        opened = projects.open_access(state.settings, project)
        assert opened is not None
        assert json.loads(opened.login_body)["password"] == "s3cret-pass"

        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        run_id = started.headers["location"].removeprefix("/review/")
        with tenancy.system():
            async with state.repo.session() as s:
                run = await s.get(Run, run_id)
        assert run is not None
        assert run.config["access"] == "login"
        assert "s3cret-pass" not in json.dumps(run.config)

        cleared = await client.post(
            "/settings/projects/shoplite-sample/access", data={"mode": "none"}, headers=SAME
        )
        assert "Test access removed" in cleared.text
        bad = await client.post(
            "/settings/projects/shoplite-sample/access",
            data={"mode": "login", "login_path": "/x", "login_body": "nope"}, headers=SAME,
        )  # fmt: skip
        assert bad.status_code == 400
        assert "JSON object" in bad.text


async def test_the_executor_gets_the_access_and_the_author_is_told(
    state: App, idp: FakeIdP
) -> None:
    state.engine.settings = state.settings
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        await client.post(
            "/settings/projects/shoplite-sample/access",
            data={"mode": "header", "header_name": "X-Api-Key", "header_value": "k-123"},
            headers=SAME,
        )
        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
    run_id = started.headers["location"].removeprefix("/review/")
    with tenancy.system():
        async with state.repo.session() as s:
            run = await s.get(Run, run_id)
        assert run is not None
        handed = await state.engine._access(run)
    assert handed is not None
    assert json.loads(handed)["header_value"] == "k-123"

    from proofline.agents.author import SIGNED_IN

    assert "auth_api" in SIGNED_IN


def test_the_secret_never_appears_on_the_docker_command_line(tmp_path: Path) -> None:
    target = Target(name="t", owner="o", base_url="http://app:8000")
    request = SandboxRequest(
        tests_dir=tmp_path, artifacts_dir=tmp_path, target=target, access='{"x": "k-123"}'
    )
    command = build_docker_command(request)
    assert "PROOFLINE_ACCESS" in command
    assert not any("k-123" in part for part in command)
    assert "k-123" not in repr(request)
    assert "access" not in request.model_dump()


# -- the fixture, in a real pytest process ----------------------------------------------


class Server(BaseHTTPRequestHandler):
    def _send(self, status: int, body: object) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("password") == "s3cret-pass":
            self._send(200, {"data": {"token": "tok-1"}})
        else:
            self._send(401, {"detail": "no"})

    def do_GET(self) -> None:
        auth = self.headers.get("Authorization") or self.headers.get("X-Api-Key")
        self._send(200 if auth in ("Bearer tok-1", "k-123") else 401, {"auth": auth})

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def app_port() -> Iterator[int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()


TESTS = """
def test_me(auth_api):
    assert auth_api.get("/api/me").status_code == 200

def test_anonymous(api):
    assert api.get("/api/me").status_code == 401
"""


@pytest.mark.parametrize(
    "access",
    [
        {"mode": "login", "login_path": "/api/login", "login_body": LOGIN,
         "token_field": "data.token", "scheme": "Bearer", "header_name": "Authorization"},
        {"mode": "header", "header_name": "X-Api-Key", "header_value": "k-123"},
    ],
)  # fmt: skip
def test_auth_api_signs_in_once_and_api_stays_anonymous(
    pytester: pytest.Pytester, app_port: int, access: dict[str, str]
) -> None:
    pytester.makepyfile(test_generated=TESTS)
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{app_port}")
    pytester._monkeypatch.setenv(sp.ACCESS_ENV, json.dumps(access))
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    result.assert_outcomes(passed=2)


def test_without_access_auth_api_tests_are_skipped_and_bad_logins_fail_clearly(
    pytester: pytest.Pytester, app_port: int
) -> None:
    pytester.makepyfile(test_generated=TESTS)
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{app_port}")
    pytester._monkeypatch.delenv(sp.ACCESS_ENV, raising=False)
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin", "-rs")
    result.assert_outcomes(passed=1, skipped=1)
    wrong = {"mode": "login", "login_path": "/api/login", "login_body": '{"password": "x"}'}
    pytester._monkeypatch.setenv(sp.ACCESS_ENV, json.dumps(wrong))
    failed = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    failed.assert_outcomes(passed=1, errors=1)
    failed.stdout.fnmatch_lines(["*signing in with the project's test access failed*401*"])


class Resetting(BaseHTTPRequestHandler):
    """Like many test environments: a reset forgets every session."""

    token = 0
    valid = ""
    logins = 0

    def _send(self, status: int, body: object) -> None:
        self.send_response(status)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/reset":
            Resetting.valid = ""
            self._send(200, {})
            return
        Resetting.logins += 1
        Resetting.valid = f"Bearer t{Resetting.logins}"
        self._send(200, {"access_token": f"t{Resetting.logins}"})

    def do_GET(self) -> None:
        ok = self.headers.get("Authorization") == Resetting.valid and self.path != "/forbidden"
        self._send(200 if ok else 401, {})

    def log_message(self, *args: object) -> None:
        pass


def test_a_reset_that_forgets_sessions_does_not_lock_the_tests_out(
    pytester: pytest.Pytester,
) -> None:
    Resetting.valid, Resetting.logins = "", 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Resetting)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    pytester.makepyfile(
        test_generated="""
import pytest

@pytest.mark.parametrize("n", [1, 2, 3])
def test_after_reset(api, auth_api, n):
    api.post("/reset")
    assert auth_api.get("/me").status_code == 200
    assert auth_api.get("/me").status_code == 200

def test_really_refused(auth_api):
    assert auth_api.get("/forbidden").status_code == 401
"""
    )
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{server.server_address[1]}")
    access = {"mode": "login", "login_path": "/login", "login_body": "{}", "scheme": "Bearer"}
    pytester._monkeypatch.setenv(sp.ACCESS_ENV, json.dumps(access))
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    server.shutdown()
    result.assert_outcomes(passed=4)
    assert Resetting.logins == 5  # one to start, one per reset, one for the real refusal


def test_the_sandbox_waits_for_an_application_that_is_waking_up() -> None:
    import socket
    import time

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert sp.wait_for_target(f"http://127.0.0.1:{port}", limit_s=0) is False

    def start_late() -> None:
        time.sleep(1.5)
        ThreadingHTTPServer(("127.0.0.1", port), Server).serve_forever()

    threading.Thread(target=start_late, daemon=True).start()
    assert sp.wait_for_target(f"http://127.0.0.1:{port}", limit_s=20) is True
