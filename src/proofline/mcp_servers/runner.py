"""runner-mcp: write and run tests, always inside the sandbox.

Modes (least privilege):
- ``author``: ``write_test`` and ``check_tests`` (collect only, never run).
- ``executor``: ``run_tests``, returning the full result as JSON.

Run as ``python -m proofline.mcp_servers.runner`` with PROOFLINE_MCP_* variables.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from proofline.config import Settings
from proofline.guardrails import PolicyViolation
from proofline.guardrails.paths import write_in_scope
from proofline.guardrails.targets import Target
from proofline.runner.aca import AcaSandbox
from proofline.runner.models import CaseResult, RunSummary, SandboxResult
from proofline.runner.names import undefined_names
from proofline.runner.sandbox import (
    LOG_TAIL_CHARS,
    SandboxLimits,
    SandboxRequest,
    run_in_sandbox,
)

Mode = Literal["author", "executor"]
SandboxFn = Callable[[SandboxRequest], Awaitable[SandboxResult]]


def describe_collection(result: SandboxResult) -> str:
    if result.timed_out:
        return "error: collection timed out"
    if result.exit_code == 0:
        return "ok: all modules collected without errors"
    return f"collection failed (exit code {result.exit_code}):\n{result.log_tail[-6000:]}"


def merge_batches(
    batches: list[tuple[str, SandboxResult]], artifacts: Path, duration_s: float
) -> SandboxResult:
    """Combine per-folder results so test ids match a single run of the whole suite."""
    cases: list[CaseResult] = []
    for folder, result in batches:
        for case in result.cases:
            classname = f"{folder}.{case.classname}" if case.classname else folder
            cases.append(
                case.model_copy(
                    update={"classname": classname, "node_id": f"{classname}::{case.name}"}
                )
            )
    codes = [r.exit_code for _, r in batches]
    exit_code = None if None in codes else max(c for c in codes if c is not None)
    logs = "\n".join(f"== {folder} ==\n{r.log_tail[-1500:]}" for folder, r in batches)
    return SandboxResult(
        run_id=batches[0][1].run_id if batches else "empty",
        exit_code=exit_code,
        timed_out=any(r.timed_out for _, r in batches),
        cases=cases,
        summary=RunSummary.of(cases, duration_s),
        artifacts_dir=artifacts,
        log_tail=logs[-LOG_TAIL_CHARS:],
        network_violations=sum(r.network_violations for _, r in batches),
    )


def build_server(
    *,
    mode: Mode,
    workspace: Path,
    artifacts: Path,
    target: Target,
    run_id: str,
    settings: Settings,
    sandbox: SandboxFn | None = None,
    access: str | None = None,
) -> MCPServer:
    server = MCPServer(
        "proofline-runner",
        instructions=f"Tests for target '{target.name}'. Code only ever runs in the sandbox.",
        log_level="CRITICAL",
    )
    batches = 0

    async def run(
        args: list[str], tests_dir: Path | None = None, select: list[str] | None = None
    ) -> SandboxResult:
        nonlocal batches
        batches += 1
        request = SandboxRequest(
            tests_dir=tests_dir or workspace,
            artifacts_dir=artifacts / f"{mode}-{batches:03d}",
            target=target,
            image=settings.runner_image,
            network=settings.sandbox_network,
            limits=SandboxLimits(timeout_s=settings.sandbox_timeout_s),
            run_id=f"{run_id}-{workspace.name}-{mode[0]}{batches:03d}",
            pytest_args=args,
            select=select or [],
            access=access,
        )
        if sandbox is not None:
            return await sandbox(request)
        if remote is not None:
            try:
                return await remote(request)
            except ValueError:
                raise  # unsafe selections are reported by run_tests itself
            except Exception as exc:  # every cause here is infrastructure
                # The MCP SDK hides unexpected exceptions behind a generic message;
                # the engine and the logs need the cause (which endpoint, which status).
                raise ToolError(f"remote sandbox failed: {type(exc).__name__}: {exc}") from exc
        return await run_in_sandbox(request, docker=settings.docker_binary)

    remote: SandboxFn | None = None
    if sandbox is None and settings.sandbox_backend == "aca":
        if not (
            settings.api_internal_url and settings.remote_sandbox_token and settings.aca_job_id
        ):
            raise RuntimeError(
                "aca backend needs PROOFLINE_API_INTERNAL_URL, "
                "PROOFLINE_REMOTE_SANDBOX_TOKEN and PROOFLINE_ACA_JOB_ID"
            )
        remote = AcaSandbox(
            api_url=settings.api_internal_url,
            sandbox_token=settings.remote_sandbox_token.get_secret_value(),
            job_id=settings.aca_job_id,
            image=settings.runner_image,
        )

    if mode == "author":

        @server.tool()
        async def write_test(path: str, content: str) -> str:
            """Create or replace a pytest module (e.g. test_us08_cart_totals.py)."""
            if not Path(path).name.startswith("test_"):
                raise ToolError("test module names must start with test_")
            try:
                write_in_scope(workspace, path, content)
            except PolicyViolation as exc:
                raise ToolError(str(exc)) from exc
            missing = undefined_names(content)
            if missing:
                names = ", ".join(f"`{name}` (line {line})" for name, line in missing)
                return (
                    f"wrote {path}, but it will fail with a NameError: {names} is never "
                    "defined there. A fixture only exists in a function that lists it as a "
                    "parameter; pass it on to the helpers that use it. Write the file again."
                )
            return f"ok: wrote {path} ({len(content)} characters)"

        @server.tool()
        async def check_tests() -> str:
            """Collect the tests in the sandbox and report errors. Does not run them."""
            return describe_collection(await run(["--collect-only"]))

    else:

        @server.tool()
        async def run_tests(select: list[str] | None = None) -> str:
            """Run the workspace's tests (or only the given pytest node ids); returns JSON."""
            if select:
                try:
                    return (await run([], select=select)).model_dump_json()
                except ValueError as exc:
                    raise ToolError(str(exc)) from exc
            folders = sorted(p for p in workspace.iterdir() if p.is_dir())
            loose = [p for p in workspace.glob("test_*.py")]
            if target.parallel_batches <= 1 or len(folders) <= 1 or loose:
                return (await run([])).model_dump_json()
            limit = asyncio.Semaphore(target.parallel_batches)
            started = time.monotonic()

            async def one(folder: Path) -> tuple[str, SandboxResult]:
                async with limit:
                    return folder.name, await run([], tests_dir=folder)

            results = await asyncio.gather(*(one(f) for f in folders))
            return merge_batches(results, artifacts, time.monotonic() - started).model_dump_json()

    return server


def main() -> None:  # pragma: no cover - exercised through the stdio integration test
    settings = Settings()
    env = os.environ
    target = Target.model_validate_json(env["PROOFLINE_MCP_TARGET_JSON"])
    mode = env["PROOFLINE_MCP_MODE"]
    if mode not in ("author", "executor"):
        raise SystemExit(f"unknown mode {mode!r}")
    server = build_server(
        mode=mode,  # type: ignore[arg-type]
        workspace=Path(env["PROOFLINE_MCP_WORKSPACE"]),
        artifacts=Path(env["PROOFLINE_MCP_ARTIFACTS"]),
        target=target,
        run_id=env["PROOFLINE_MCP_RUN_ID"],
        settings=settings,
        access=env.get("PROOFLINE_MCP_ACCESS"),
    )
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":  # pragma: no cover
    main()
