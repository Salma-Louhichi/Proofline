"""Run a folder of tests inside a locked-down, throwaway Docker container.

Container hardening (see docs/security.md):

* non-root user, read-only root filesystem, every Linux capability dropped,
  ``no-new-privileges``;
* 2 CPUs, 2 GB RAM (no swap), 256 processes;
* the tests folder is mounted read-only; only ``/artifacts`` is writable, plus a
  small ``noexec`` tmpfs for ``/tmp``;
* attached only to the sandbox network, which is ``internal`` (no route to the
  internet) and contains just the app under test;
* killed after the timeout, removed after the run (``--rm``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from proofline.guardrails.targets import Target
from proofline.runner.junit import JUnitError, parse_junit_file
from proofline.runner.models import RunSummary, SandboxResult, is_safe_node

CONTAINER_TESTS = "/work/tests"
CONTAINER_ARTIFACTS = "/artifacts"
LOG_TAIL_CHARS = 4000


class SandboxLimits(BaseModel):
    cpus: float = Field(default=2.0, gt=0, le=8)
    memory_mb: int = Field(default=2048, ge=128, le=16384)
    pids: int = Field(default=512, ge=16, le=4096)  # Chromium alone uses ~100 threads
    shm_mb: int = Field(default=256, ge=64, le=2048)
    tmpfs_mb: int = Field(default=256, ge=16, le=2048)
    timeout_s: float = Field(default=600.0, gt=0, le=3600)
    per_test_timeout_s: int = Field(default=60, ge=1, le=600)


class SandboxRequest(BaseModel):
    tests_dir: Path
    artifacts_dir: Path
    target: Target
    image: str = "proofline-runner:dev"
    network: str = "proofline-sandbox"
    limits: SandboxLimits = Field(default_factory=SandboxLimits)
    run_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    pytest_args: list[str] = Field(default_factory=list)
    select: list[str] = Field(
        default_factory=list, description="Run only these pytest node ids (default: everything)."
    )
    # The project's test credentials (JSON), for the auth_api fixture. Never logged,
    # never on a command line: docker reads it from its own environment.
    access: str | None = Field(default=None, repr=False, exclude=True)

    @field_validator("select")
    @classmethod
    def _safe_nodes(cls, nodes: list[str]) -> list[str]:
        bad = [n for n in nodes if not is_safe_node(n)]
        if bad:
            raise ValueError(f"not a plain pytest node id: {bad[0]!r}")
        return nodes


ACCESS_ENV = "PROOFLINE_ACCESS"


def container_name(run_id: str) -> str:
    return f"proofline-run-{run_id}"


def build_docker_command(request: SandboxRequest, docker: str = "docker") -> list[str]:
    """The exact ``docker run`` invocation. Pure function, so it is unit-tested."""
    limits = request.limits
    env = {
        "TARGET_BASE_URL": request.target.url,
        "PROOFLINE_ALLOWED_HOSTS": request.target.allowlist,
        "PROOFLINE_VIOLATIONS_FILE": f"{CONTAINER_ARTIFACTS}/network-violations.jsonl",
        "PROOFLINE_READ_ONLY": "0" if request.target.test_env else "1",
        "PROOFLINE_RUN_ID": request.run_id,
    }
    command = [
        docker, "run", "--rm",
        "--name", container_name(request.run_id),
        "--label", "proofline.run=true",
        "--network", request.network,
        "--user", "10001:10001",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--cpus", f"{limits.cpus:g}",
        "--memory", f"{limits.memory_mb}m",
        "--memory-swap", f"{limits.memory_mb}m",
        "--pids-limit", str(limits.pids),
        "--tmpfs", f"/tmp:rw,noexec,nosuid,size={limits.tmpfs_mb}m",  # noqa: S108
        "--shm-size", f"{limits.shm_mb}m",
        "--mount", f"type=bind,src={request.tests_dir.resolve()},dst={CONTAINER_TESTS},readonly",
        "--mount", f"type=bind,src={request.artifacts_dir.resolve()},dst={CONTAINER_ARTIFACTS}",
    ]  # fmt: skip
    for key, value in env.items():
        command += ["--env", f"{key}={value}"]
    if request.access:
        command += ["--env", ACCESS_ENV]  # the value comes from docker's environment
    command += [
        request.image,
        f"--timeout={limits.per_test_timeout_s}",
        *request.pytest_args,
        *([f"{CONTAINER_TESTS}/{n}" for n in request.select] or [CONTAINER_TESTS]),
    ]
    return command


def _count_lines(path: Path) -> int:
    if not path.is_file():
        return 0
    with path.open(encoding="utf-8", errors="replace") as fh:
        return sum(1 for line in fh if line.strip())


async def _kill(docker: str, name: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        docker, "kill", name,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    await proc.wait()


async def run_in_sandbox(request: SandboxRequest, docker: str = "docker") -> SandboxResult:
    """Run the tests and return parsed results. Cancelling the task kills the container."""
    if not request.tests_dir.is_dir():
        raise FileNotFoundError(f"tests folder not found: {request.tests_dir}")
    request.artifacts_dir.mkdir(parents=True, exist_ok=True)
    # The container runs as uid 10001, which must be able to write artifacts.
    request.artifacts_dir.chmod(0o777)

    name = container_name(request.run_id)
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *build_docker_command(request, docker),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, ACCESS_ENV: request.access} if request.access else None,
    )
    assert proc.stdout is not None
    reader = asyncio.create_task(proc.stdout.read())
    timed_out = False
    try:
        await asyncio.wait_for(proc.wait(), timeout=request.limits.timeout_s)
    except TimeoutError:
        timed_out = True
        await _kill(docker, name)
        await proc.wait()
    except asyncio.CancelledError:
        await _kill(docker, name)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), timeout=10)
        raise
    output = (await reader).decode("utf-8", errors="replace")
    duration = time.monotonic() - started
    (request.artifacts_dir / "runner.log").write_text(output, encoding="utf-8")

    try:
        cases = parse_junit_file(request.artifacts_dir / "junit.xml")
    except JUnitError:
        cases = []
    return SandboxResult(
        run_id=request.run_id,
        exit_code=None if timed_out else proc.returncode,
        timed_out=timed_out,
        cases=cases,
        summary=RunSummary.of(cases, duration),
        artifacts_dir=request.artifacts_dir,
        log_tail=output[-LOG_TAIL_CHARS:],
        network_violations=_count_lines(request.artifacts_dir / "network-violations.jsonl"),
    )


async def reap_containers(run_id: str, docker: str = "docker") -> int:
    """Remove every sandbox container a run left behind (after a cancel or a crash)."""
    proc = await asyncio.create_subprocess_exec(
        docker, "ps", "-aq", "--filter", "label=proofline.run=true",
        "--filter", f"name={container_name(run_id)}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    out, _ = await proc.communicate()
    ids = out.decode().split()
    if ids:
        rm = await asyncio.create_subprocess_exec(
            docker, "rm", "-f", *ids,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        await rm.wait()
    return len(ids)
