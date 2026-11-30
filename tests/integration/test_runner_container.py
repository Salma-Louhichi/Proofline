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
    names = subprocess.run(  # noqa: ASYNC221 (container is already gone; nothing to await)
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
