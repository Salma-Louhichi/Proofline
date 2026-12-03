"""Connect agents to MCP servers.

Agents never call tool code directly: they get :class:`Tool` objects whose
handlers forward to an MCP server, filtered by a per-agent allowlist. In
production the servers are subprocesses (stdio); in tests they run in-process.
"""

from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from mcp import Client, StdioServerParameters
from mcp.server.mcpserver import MCPServer

from proofline.agents.base import Tool
from proofline.llm.types import ToolSpec
from proofline.telemetry import tracer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterable, Mapping
    from pathlib import Path

ServerSource = MCPServer | StdioServerParameters

# Environment the tool servers may inherit. API keys are deliberately absent.
_INHERITED = ("PATH", "HOME", "LANG", "TMPDIR", "DOCKER_HOST", "DOCKER_CONFIG")
_INHERITED_PREFIX = ("PROOFLINE_RUNNER_", "PROOFLINE_SANDBOX_", "PROOFLINE_DOCKER_")


class ToolCallError(RuntimeError):
    pass


def stdio_server(
    module: str,
    env: Mapping[str, str],
    cwd: Path,
    inherit_prefixes: tuple[str, ...] = (),
) -> StdioServerParameters:
    """Launch ``python -m <module>`` with a minimal environment (no LLM credentials).

    ``inherit_prefixes`` lets one specific server receive its own secrets (only
    tracker-mcp gets ``PROOFLINE_TRACKER_*``, which holds the GitHub token).
    """
    prefixes = _INHERITED_PREFIX + inherit_prefixes
    inherited = {k: v for k, v in os.environ.items() if k in _INHERITED or k.startswith(prefixes)}
    return StdioServerParameters(
        command=sys.executable, args=["-m", module], env={**inherited, **env}, cwd=str(cwd)
    )


def _text(result: Any) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", None) == "text")


def _single_leaf(group: BaseExceptionGroup[BaseException]) -> BaseException | None:
    leaves: list[BaseException] = []

    def walk(exc: BaseException) -> None:
        if isinstance(exc, BaseExceptionGroup):
            for inner in exc.exceptions:
                walk(inner)
        else:
            leaves.append(exc)

    walk(group)
    return leaves[0] if len(leaves) == 1 else None


@asynccontextmanager
async def _client(server: ServerSource) -> AsyncIterator[Client]:
    """The MCP client runs its body in a task group, which wraps any exception the
    body raises in an ExceptionGroup. Unwrap single errors so callers can catch
    AgentError, BudgetExceededError and friends normally."""
    try:
        async with Client(server) as client:
            yield client
    except BaseExceptionGroup as group:
        leaf = _single_leaf(group)
        if leaf is None:
            raise
        raise leaf from None


@asynccontextmanager
async def mcp_tools(
    server: ServerSource, allow: Iterable[str] | None = None
) -> AsyncIterator[list[Tool]]:
    allowed = set(allow) if allow is not None else None
    async with _client(server) as client:
        listed = await client.list_tools()
        tools: list[Tool] = []
        for tool in listed.tools:
            if allowed is not None and tool.name not in allowed:
                continue

            async def handler(args: dict[str, Any], _name: str = tool.name) -> str:
                with tracer().start_as_current_span(f"tool {_name}") as span:
                    span.set_attribute("proofline.tool", _name)
                    result = await client.call_tool(_name, args)
                    span.set_attribute("proofline.tool_error", bool(result.is_error))
                text = _text(result)
                return f"error: {text}" if result.is_error else text

            spec = ToolSpec(
                name=tool.name, description=tool.description or "", parameters=tool.input_schema
            )
            tools.append(Tool(spec, handler))
        yield tools


async def call_tool(server: ServerSource, name: str, arguments: dict[str, Any]) -> str:
    """One call from orchestration code (not an agent). Errors raise."""
    async with _client(server) as client:
        result = await client.call_tool(name, arguments)
    if result.is_error:
        raise ToolCallError(_text(result))
    return _text(result)
