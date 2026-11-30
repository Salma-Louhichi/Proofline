"""runner-mcp: write and run tests, always inside the sandbox.

Modes (least privilege):
- ``author``: ``write_test`` and ``check_tests`` (collect only, never run).
- ``executor``: ``run_tests``, returning the full result as JSON.

Run as ``python -m proofline.mcp_servers.runner`` with PROOFLINE_MCP_* variables.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from proofline.config import Settings
from proofline.guardrails import PolicyViolation
from proofline.guardrails.paths import write_in_scope
from proofline.guardrails.targets import Target, TargetRegistry
from proofline.runner.models import SandboxResult
from proofline.runner.sandbox import SandboxLimits, SandboxRequest, run_in_sandbox

Mode = Literal["author", "executor"]
SandboxFn = Callable[[SandboxRequest], Awaitable[SandboxResult]]


def describe_collection(result: SandboxResult) -> str:
    if result.timed_out:
        return "error: collection timed out"
    if result.exit_code == 0:
        return "ok: all modules collected without errors"
    return f"collection failed (exit code {result.exit_code}):\n{result.log_tail[-6000:]}"


def build_server(
    *,
    mode: Mode,
    workspace: Path,
    artifacts: Path,
    target: Target,
    run_id: str,
    settings: Settings,
    sandbox: SandboxFn | None = None,
) -> MCPServer:
    server = MCPServer(
        "proofline-runner",
        instructions=f"Tests for target '{target.name}'. Code only ever runs in the sandbox.",
        log_level="CRITICAL",
    )
    batches = 0

    async def run(args: list[str]) -> SandboxResult:
        nonlocal batches
        batches += 1
        request = SandboxRequest(
            tests_dir=workspace,
            artifacts_dir=artifacts / f"{mode}-{batches:03d}",
            target=target,
            image=settings.runner_image,
            network=settings.sandbox_network,
            limits=SandboxLimits(timeout_s=settings.sandbox_timeout_s),
            run_id=f"{run_id}-{workspace.name}-{mode[0]}{batches:03d}",
            pytest_args=args,
        )
        if sandbox is not None:
            return await sandbox(request)
        return await run_in_sandbox(request, docker=settings.docker_binary)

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
            return f"ok: wrote {path} ({len(content)} characters)"

        @server.tool()
        async def check_tests() -> str:
            """Collect the tests in the sandbox and report errors. Does not run them."""
            return describe_collection(await run(["--collect-only"]))

    else:

        @server.tool()
        async def run_tests() -> str:
            """Run every test module in the workspace; returns the result as JSON."""
            return (await run([])).model_dump_json()

    return server


def main() -> None:  # pragma: no cover - exercised through the stdio integration test
    settings = Settings()
    env = os.environ
    target = TargetRegistry.load(Path(env["PROOFLINE_MCP_TARGETS_FILE"])).get(
        env["PROOFLINE_MCP_TARGET"]
    )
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
    )
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":  # pragma: no cover
    main()
