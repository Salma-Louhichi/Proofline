from __future__ import annotations

import asyncio
import stat
from pathlib import Path

import pytest

from proofline.guardrails.targets import Target
from proofline.runner.models import Outcome
from proofline.runner.sandbox import (
    SandboxLimits,
    SandboxRequest,
    build_docker_command,
    container_name,
    run_in_sandbox,
)

TARGET = Target(name="shoplite", owner="me", base_url="http://shoplite:8000", test_env=True)


def request(tmp_path: Path, **overrides: object) -> SandboxRequest:
    tests = tmp_path / "tests"
    tests.mkdir(exist_ok=True)
    data: dict[str, object] = {
        "tests_dir": tests,
        "artifacts_dir": tmp_path / "artifacts",
        "target": TARGET,
        "run_id": "abc123",
    }
    data.update(overrides)
    return SandboxRequest.model_validate(data)


def flag_value(command: list[str], flag: str) -> list[str]:
    return [command[i + 1] for i, part in enumerate(command) if part == flag]


def test_command_applies_every_hardening_flag(tmp_path: Path) -> None:
    cmd = build_docker_command(request(tmp_path))
    assert cmd[:3] == ["docker", "run", "--rm"]
    for flag in ("--read-only",):
        assert flag in cmd
    assert flag_value(cmd, "--cap-drop") == ["ALL"]
    assert flag_value(cmd, "--security-opt") == ["no-new-privileges"]
    assert flag_value(cmd, "--user") == ["10001:10001"]
    assert flag_value(cmd, "--network") == ["proofline-sandbox"]
    assert flag_value(cmd, "--cpus") == ["2"]
    assert flag_value(cmd, "--memory") == flag_value(cmd, "--memory-swap") == ["2048m"]
    assert flag_value(cmd, "--pids-limit") == ["512"]
    assert flag_value(cmd, "--shm-size") == ["256m"]
    assert flag_value(cmd, "--name") == [container_name("abc123")]
    tmpfs = flag_value(cmd, "--tmpfs")[0]
    assert "noexec" in tmpfs
    assert "nosuid" in tmpfs


def test_tests_are_mounted_read_only_and_artifacts_writable(tmp_path: Path) -> None:
    mounts = flag_value(build_docker_command(request(tmp_path)), "--mount")
    tests_mount = next(m for m in mounts if "dst=/work/tests" in m)
    artifacts_mount = next(m for m in mounts if "dst=/artifacts" in m)
    assert tests_mount.endswith(",readonly")
    assert "readonly" not in artifacts_mount


def test_environment_passes_target_and_allowlist(tmp_path: Path) -> None:
    env = flag_value(build_docker_command(request(tmp_path)), "--env")
    assert "TARGET_BASE_URL=http://shoplite:8000" in env
    assert "PROOFLINE_ALLOWED_HOSTS=shoplite:8000" in env
    assert "PROOFLINE_READ_ONLY=0" in env


def test_non_test_targets_run_read_only(tmp_path: Path) -> None:
    prod = TARGET.model_copy(update={"test_env": False})
    env = flag_value(build_docker_command(request(tmp_path, target=prod)), "--env")
    assert "PROOFLINE_READ_ONLY=1" in env


def test_image_and_pytest_args_come_last(tmp_path: Path) -> None:
    req = request(tmp_path, image="runner:x", pytest_args=["-k", "cart"])
    req.limits = SandboxLimits(per_test_timeout_s=5)
    cmd = build_docker_command(req, docker="/usr/bin/docker")
    assert cmd[0] == "/usr/bin/docker"
    assert cmd[-5:] == ["runner:x", "--timeout=5", "-k", "cart", "/work/tests"]


def test_selected_nodes_replace_the_folder(tmp_path: Path) -> None:
    req = request(tmp_path, select=["us08/test_a.py::test_x[chromium]"])
    assert build_docker_command(req)[-1] == "/work/tests/us08/test_a.py::test_x[chromium]"


@pytest.mark.parametrize(
    "node",
    [
        "us09/test_checkout.py::test_order[alice@example.com-2]",
        "us09/test_checkout.py::test_order[a b..c]",
        "us09_ui/test_ui.py::TestUS09::test_place[chromium]",
    ],
)
def test_parametrize_ids_with_free_text_are_selectable(tmp_path: Path, node: str) -> None:
    assert build_docker_command(request(tmp_path, select=[node]))[-1] == f"/work/tests/{node}"


@pytest.mark.parametrize(
    "node",
    [
        "--pdb",
        "../x.py::t",
        "us08/test_a.py",
        "a.py::t; rm -rf /",
        "/etc/x.py::t",
        "a.py::t[x\n--pdb]",
        "a.py::t[x]extra",
    ],
)
def test_unsafe_selections_are_refused(tmp_path: Path, node: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="node id"):
        request(tmp_path, select=[node])


# -- run_in_sandbox with a fake docker binary (see tests/conftest.py) ---------------


async def test_run_parses_results(
    tmp_path: Path, fake_docker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DOCKER_MODE", "violations")
    result = await run_in_sandbox(request(tmp_path), docker=fake_docker)
    assert result.exit_code == 1
    assert not result.timed_out
    assert [c.outcome for c in result.cases] == [Outcome.PASSED, Outcome.FAILED]
    assert result.summary.failed == 1
    assert result.network_violations == 2
    assert not result.ok
    assert "collected 2 items" in (tmp_path / "artifacts" / "runner.log").read_text()
    assert stat.S_IMODE((tmp_path / "artifacts").stat().st_mode) == 0o777


async def test_missing_report_gives_empty_cases(
    tmp_path: Path, fake_docker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DOCKER_MODE", "crash")
    result = await run_in_sandbox(request(tmp_path), docker=fake_docker)
    assert result.cases == []
    assert result.exit_code == 1
    assert not result.ok


async def test_timeout_kills_the_container(
    tmp_path: Path, fake_docker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DOCKER_MODE", "sleep")
    req = request(tmp_path)
    req.limits = SandboxLimits(timeout_s=0.5)
    result = await asyncio.wait_for(run_in_sandbox(req, docker=fake_docker), timeout=10)
    assert result.timed_out
    assert result.exit_code is None
    assert not result.ok


async def test_cancelling_kills_the_container(
    tmp_path: Path, fake_docker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_DOCKER_MODE", "sleep")
    task = asyncio.create_task(run_in_sandbox(request(tmp_path), docker=fake_docker))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)


async def test_missing_tests_folder(tmp_path: Path) -> None:
    req = request(tmp_path, tests_dir=tmp_path / "nope")
    with pytest.raises(FileNotFoundError):
        await run_in_sandbox(req)
