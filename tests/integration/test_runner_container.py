"""The real runner image against the real ShopLite container.

Needs `docker compose up -d shoplite` and the runner image
(`docker compose --profile build-only build runner`). Run with `pytest -m docker`.
"""

from __future__ import annotations

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from proofline.guardrails.targets import Target
from proofline.runner.models import Outcome, SandboxResult
from proofline.runner.sandbox import SandboxLimits, SandboxRequest, run_in_sandbox

pytestmark = pytest.mark.docker

SHOPLITE = Target(name="shoplite", owner="ci", base_url="http://shoplite:8000", test_env=True)


@pytest.fixture(scope="module", autouse=True)
def _docker_ready() -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    probe = subprocess.run(
        ["docker", "image", "inspect", "proofline-runner:dev"], capture_output=True, check=False
    )
    if probe.returncode != 0:
        pytest.skip("runner image proofline-runner:dev is not built")


async def run_suite(tmp_path: Path, source: str, **limits: float) -> SandboxResult:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_generated.py").write_text(textwrap.dedent(source))
    request = SandboxRequest(
        tests_dir=tests,
        artifacts_dir=tmp_path / "artifacts",
        target=SHOPLITE,
        limits=SandboxLimits.model_validate(limits),
    )
    return await run_in_sandbox(request)


async def test_smoke_suite_passes(repo_root: Path, tmp_path: Path) -> None:
    request = SandboxRequest(
        tests_dir=repo_root / "examples" / "shoplite_smoke",
        artifacts_dir=tmp_path / "artifacts",
        target=SHOPLITE,
    )
    result = await run_in_sandbox(request)
    assert result.ok, result.log_tail
    assert result.summary.passed == 4
    assert result.network_violations == 1  # the deliberate example.com probe


async def test_raw_socket_bypassing_the_guard_still_has_no_route_out(tmp_path: Path) -> None:
    # _socket is the C module: this skips the Python-level guard entirely, so
    # only the internal Docker network stands between the test and the internet.
    result = await run_suite(
        tmp_path,
        """
        import _socket, pytest

        def test_escape():
            s = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
            s.settimeout(3)
            with pytest.raises(OSError):
                s.connect(("1.1.1.1", 443))
        """,
    )
    assert result.ok, result.log_tail


async def test_filesystem_is_read_only_and_user_is_unprivileged(tmp_path: Path) -> None:
    result = await run_suite(
        tmp_path,
        """
        import os, pathlib, pytest

        def test_root_fs_is_read_only():
            with pytest.raises(OSError):
                pathlib.Path("/usr/evil").write_text("x")

        def test_tests_folder_is_read_only():
            with pytest.raises(OSError):
                pathlib.Path("/work/tests/new.py").write_text("x")

        def test_not_root():
            assert os.getuid() == 10001

        def test_tmp_is_noexec():
            script = pathlib.Path("/tmp/x.sh")
            script.write_text("#!/bin/sh\\necho hi\\n")
            script.chmod(0o755)
            with pytest.raises(PermissionError):
                os.execv(str(script), [str(script)])
        """,
    )
    assert result.ok, result.log_tail
    assert result.summary.passed == 4


async def test_batch_timeout_kills_the_container(tmp_path: Path) -> None:
    result = await run_suite(
        tmp_path,
        """
        import time

        def test_hangs():
            time.sleep(120)
        """,
        timeout_s=8,
    )
    assert result.timed_out
    names = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"name=proofline-run-{result.run_id}"],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert names.strip() == ""


async def test_per_test_timeout_fails_only_that_test(tmp_path: Path) -> None:
    result = await run_suite(
        tmp_path,
        """
        import time

        def test_slow():
            time.sleep(30)

        def test_fast():
            pass
        """,
        per_test_timeout_s=2,
    )
    outcomes = {c.name: c.outcome for c in result.cases}
    assert outcomes == {"test_slow": Outcome.FAILED, "test_fast": Outcome.PASSED}


async def test_bench_scoring_against_real_bug_containers(repo_root: Path, tmp_path: Path) -> None:
    from proofline.bench.score import score_suite

    suite = tmp_path / "suite"
    shutil.copytree(repo_root / "examples" / "shoplite_smoke", suite)
    score = await score_suite(
        suite=suite, bench_dir=repo_root / "benchmark", artifacts=tmp_path / "bench",
        only=["B01", "B07"],
    )  # fmt: skip
    by_id = {b.variant: b for b in score.bugs}
    assert score.false_alarms == 0
    assert by_id["B07"].detecting == ["test_smoke::test_discount_rounds_half_up"]
    assert not by_id["B01"].detected  # the smoke suite never buys two of anything


async def test_engine_through_stdio_mcp_servers_and_real_sandbox(
    repo_root: Path, tmp_path: Path
) -> None:
    """Planner/Author are scripted; everything else is real: MCP subprocesses,
    the runner image, the internal network and ShopLite."""
    from fakes import ScriptedLLM, new_run
    from proofline.guardrails.targets import TargetRegistry
    from proofline.llm.client import FakeLLMClient
    from proofline.orchestrator.engine import Engine, StdioToolServers
    from proofline.orchestrator.states import RunState
    from proofline.storage.repo import Repository, make_engine

    plan = {"cases": [{"id": "TC-001", "story_id": "US-08", "criterion_id": "AC-08.3",
                       "title": "rounding", "type": "api", "priority": "high",
                       "steps": ["s"], "expected": "200"}]}  # fmt: skip
    source = (
        "def test_tc001_rounding(api):\n"
        "    api.post('/api/test/reset')\n"
        "    t = api.post('/api/auth/login', json={'email': 'alice@shoplite.test',"
        " 'password': 'alice-pass-123'}).json()['access_token']\n"
        "    h = {'Authorization': f'Bearer {t}'}\n"
        "    api.post('/api/cart/items', json={'product_id': 3, 'quantity': 1}, headers=h)\n"
        "    cart = api.post('/api/cart/discount', json={'code': 'SAVE10'}, headers=h).json()\n"
        "    assert cart['discount_cents'] == 200\n"
    )
    steps = [
        plan,
        FakeLLMClient.tool_call("search_specs", query="discount rounding"),
        FakeLLMClient.tool_call("write_test", path="test_us08.py", content=source),
        FakeLLMClient.tool_call("check_tests"),
        '{"files": [{"path": "test_us08.py", "case_ids": ["TC-001"]}]}',
    ]
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    engine = Engine(repo=repo, registry=registry, runs_dir=tmp_path / "runs",
                    llm_factory=ScriptedLLM(steps), servers=StdioToolServers(repo_root / "targets.yaml"))  # fmt: skip
    run_id = await new_run(repo, registry)
    run = await engine.drive(run_id)
    await repo.engine.dispose()

    assert run.state == RunState.COMPLETED, run.stop_reason
    assert run.execution is not None
    assert run.execution["summary"]["passed"] == 1
    assert "1 of 37 acceptance criteria" in (run.report or "")


async def test_browser_tests_run_in_the_sandbox(repo_root: Path, tmp_path: Path) -> None:
    request = SandboxRequest(
        tests_dir=repo_root / "examples" / "shoplite_ui_smoke",
        artifacts_dir=tmp_path / "artifacts",
        target=SHOPLITE,
    )
    result = await run_in_sandbox(request)
    assert result.ok, result.log_tail
    assert result.summary.passed == 3


async def test_playwright_mcp_container_reaches_only_the_target() -> None:
    from mcp import Client, StdioServerParameters
    from mcp.types import TextContent

    from proofline.config import Settings
    from proofline.orchestrator.engine import browser_command

    image = Settings(_env_file=None).playwright_mcp_image
    cmd = browser_command(image=image, network="proofline-sandbox", target=SHOPLITE)
    async with Client(StdioServerParameters(command=cmd[0], args=cmd[1:])) as client:
        page = await client.call_tool("browser_navigate", {"url": "http://shoplite:8000/login"})
        assert not page.is_error
        snapshot = await client.call_tool("browser_snapshot", {})
        text = "\n".join(c.text for c in snapshot.content if isinstance(c, TextContent))
        assert 'textbox "Email"' in text
        assert 'button "Log in"' in text
        outside = await client.call_tool("browser_navigate", {"url": "https://example.com"})
        assert outside.is_error


async def test_pgvector_store_against_real_postgres(repo_root: Path) -> None:
    import asyncio

    from proofline.rag.chunks import build_chunks
    from proofline.rag.embeddings import HashingEmbedder
    from proofline.rag.store import PgVectorStore
    from proofline.specs import StorySet, load_openapi, openapi_operations
    from proofline.storage.repo import make_engine

    name = "proofline-test-pgvector"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "-e",
            "POSTGRES_PASSWORD=test",
            "-p",
            "127.0.0.1::5432",
            "pgvector/pgvector:pg17",
        ],
        check=True,
        capture_output=True,
    )
    try:
        port = (
            subprocess.run(
                ["docker", "port", name, "5432"], capture_output=True, text=True, check=True
            )
            .stdout.strip()
            .rsplit(":", 1)[1]
        )
        engine = make_engine(f"postgresql+asyncpg://postgres:test@127.0.0.1:{port}/postgres")
        for _ in range(60):
            try:
                async with engine.connect():
                    break
            except Exception:
                await asyncio.sleep(0.5)
        stories = StorySet.load(repo_root / "benchmark/shoplite/stories.yaml")
        chunks = build_chunks(
            stories, openapi_operations(load_openapi(repo_root / "benchmark/shoplite/openapi.json"))
        )
        embedder, store = HashingEmbedder(), PgVectorStore(engine)
        assert not await store.exists("specs-test")
        await store.upsert("specs-test", chunks, await embedder.embed([c.text for c in chunks]))
        assert await store.exists("specs-test")
        [query] = await embedder.embed(["cancel order restock"])
        hits = await store.search("specs-test", query, 3, kind="story")
        assert len(hits) == 3
        assert all(c.kind == "story" for _, c in hits)
        assert len(await store.export("specs-test")) == len(chunks)
        await engine.dispose()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


async def test_remote_runner_entry_point_round_trip(repo_root: Path, tmp_path: Path) -> None:
    """The runner image's Azure entry point, against a real API served from this test."""
    import asyncio
    import base64
    import socket
    import threading

    import httpx
    import uvicorn
    from pydantic import SecretStr

    from fakes import FakeSandbox, ScriptedLLM, make_engine_for
    from proofline.api.app import create_app
    from proofline.config import Settings
    from proofline.guardrails.targets import TargetRegistry
    from proofline.runner.aca import pack
    from proofline.storage.repo import Repository, make_engine
    from proofline.wiring import App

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
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(create_app(state), host="0.0.0.0", port=port, log_level="error")  # noqa: S104 (the runner container must reach it)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
            for _ in range(50):
                try:
                    await client.get("/api/health")
                    break
                except httpx.ConnectError:
                    await asyncio.sleep(0.1)
            suite = tmp_path / "suite" / "us01"
            suite.mkdir(parents=True)
            (suite / "test_a.py").write_text(
                "def test_tc001_ok():\n    assert 1 + 1 == 2\n\ndef test_tc002_bad():\n    assert 1 == 2\n"
            )
            job = (
                await client.post(
                    "/api/sandbox/jobs",
                    headers={"Authorization": "Bearer sbx"},
                    json={
                        "label": "it",
                        "suite_b64": base64.b64encode(pack(tmp_path / "suite")).decode(),
                    },
                )
            ).json()
            base = f"http://host.docker.internal:{port}/api/sandbox/jobs/{job['job_id']}"
            done = await asyncio.create_subprocess_exec(
                "docker",
                "run",
                "--rm",
                "--add-host=host.docker.internal:host-gateway",
                "-e",
                f"PROOFLINE_SUITE_URL={base}/suite",
                "-e",
                f"PROOFLINE_RESULT_URL={base}/result",
                "-e",
                f"PROOFLINE_RUNNER_TOKEN={job['runner_token']}",
                "-e",
                "PROOFLINE_ALLOWED_HOSTS=nothing:1",
                "-e",
                'PROOFLINE_PYTEST_ARGS=["."]',
                "--entrypoint",
                "python",
                "proofline-runner:dev",
                "/opt/proofline/remote_runner.py",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            output, _ = await done.communicate()
            assert done.returncode == 0, output.decode()
            status = (
                await client.get(
                    f"/api/sandbox/jobs/{job['job_id']}", headers={"Authorization": "Bearer sbx"}
                )
            ).json()
        assert status["status"] == "done"
        assert 'name="test_tc001_ok"' in status["result"]["junit_xml"]
        assert status["result"]["exit_code"] == 1  # one test fails on purpose
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        await repo.engine.dispose()


async def test_a_failed_browser_test_says_what_the_page_showed(tmp_path: Path) -> None:
    result = await run_suite(
        tmp_path,
        """
        from playwright.sync_api import Page, expect

        def test_tc041_no_results(page: Page):
            page.goto("/?q=zxqwyv")
            expect(page.get_by_role("listitem")).to_have_count(0, timeout=500)

        def test_tc007_login(page: Page):
            page.goto("/login")
            page.get_by_label("Password").fill("hunter2-typed")
            expect(page.get_by_text("not there")).to_be_visible(timeout=500)
        """,
    )
    empty, login = result.cases
    assert empty.outcome is Outcome.FAILED
    assert "listitem: No products match your search." in empty.http[-1].response_body
    assert "/?q=zxqwyv when the test failed" in empty.http[-1].response_body
    assert 'textbox "Password"' in login.http[-1].response_body
    assert "hunter2-typed" not in login.http[-1].response_body
