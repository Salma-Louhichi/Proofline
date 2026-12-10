from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from fakes import FakeSandbox
from proofline.config import Settings
from proofline.guardrails.targets import Target
from proofline.mcp_client import ToolCallError, call_tool, mcp_tools, stdio_server
from proofline.mcp_servers import runner, specs
from proofline.runner.models import SandboxResult
from proofline.specs import StorySet, load_openapi, openapi_operations

TARGET = Target(name="shoplite", owner="me", base_url="http://shoplite:8000", test_env=True)


def runner_server(tmp_path: Path, mode: runner.Mode, sandbox: FakeSandbox) -> MCPServer:
    return runner.build_server(
        mode=mode, workspace=tmp_path / "ws", artifacts=tmp_path / "art", target=TARGET,
        run_id="r1", settings=Settings(), sandbox=sandbox,
    )  # fmt: skip


async def tool_names(server: MCPServer) -> set[str]:
    async with Client(server) as client:
        return {t.name for t in (await client.list_tools()).tools}


async def test_modes_expose_least_privilege(tmp_path: Path) -> None:
    sandbox = FakeSandbox()
    assert await tool_names(runner_server(tmp_path, "author", sandbox)) == {
        "write_test", "check_tests",
    }  # fmt: skip
    assert await tool_names(runner_server(tmp_path, "executor", sandbox)) == {"run_tests"}


async def test_write_and_check_through_mcp(tmp_path: Path) -> None:
    sandbox = FakeSandbox()
    (tmp_path / "ws").mkdir()
    async with mcp_tools(runner_server(tmp_path, "author", sandbox)) as tools:
        by_name = {t.spec.name: t for t in tools}
        ok = await by_name["write_test"].handler({"path": "test_a.py", "content": "x = 1\n"})
        assert ok.startswith("ok: wrote test_a.py")
        helper = await by_name["write_test"].handler(
            {"path": "test_b.py", "content": "def get():\n    return api.get('/')\n"}
        )
        assert "`api` (line 2) is never defined" in str(helper)
        refused = await by_name["write_test"].handler({"path": "conftest.py", "content": ""})
        assert refused.startswith("error:")
        escape = await by_name["write_test"].handler({"path": "../test_x.py", "content": ""})
        assert "illegal path segment" in escape
        assert (await by_name["check_tests"].handler({})).startswith("ok:")
    assert (tmp_path / "ws" / "test_a.py").read_text() == "x = 1\n"
    assert not (tmp_path / "conftest.py").exists()
    request = sandbox.requests[0]
    assert request.pytest_args == ["--collect-only"]
    assert request.target.name == "shoplite"


async def test_run_tests_returns_full_result_json(tmp_path: Path) -> None:
    sandbox = FakeSandbox(failing={"test_b"})
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "test_x.py").write_text(
        "def test_a(api):\n    pass\ndef test_b(api):\n    pass\n"
    )
    raw = await call_tool(runner_server(tmp_path, "executor", sandbox), "run_tests", {})
    result = SandboxResult.model_validate_json(raw)
    assert result.summary.passed == 1
    assert result.summary.failed == 1


async def test_call_tool_raises_on_tool_error(tmp_path: Path) -> None:
    with pytest.raises(ToolCallError, match="test_"):
        await call_tool(runner_server(tmp_path, "author", FakeSandbox()), "write_test",
                        {"path": "helpers.py", "content": ""})  # fmt: skip


async def test_allowlist_filters_tools(tmp_path: Path) -> None:
    async with mcp_tools(
        runner_server(tmp_path, "author", FakeSandbox()), allow={"check_tests"}
    ) as tools:
        assert [t.spec.name for t in tools] == ["check_tests"]


def test_describe_collection() -> None:
    def result(**kw: object) -> SandboxResult:
        return SandboxResult.model_validate({"run_id": "r", "artifacts_dir": ".", **kw})

    assert "timed out" in runner.describe_collection(result(exit_code=None, timed_out=True))
    assert runner.describe_collection(result(exit_code=0)).startswith("ok")
    failed = runner.describe_collection(result(exit_code=2, log_tail="SyntaxError: x"))
    assert "SyntaxError" in failed


@pytest.fixture
def specs_server(repo_root: Path) -> MCPServer:
    stories = StorySet.load(repo_root / "benchmark/shoplite/stories.yaml")
    ops = openapi_operations(load_openapi(repo_root / "benchmark/shoplite/openapi.json"))
    return specs.build_server(stories, ops)


async def test_specs_tools(specs_server: MCPServer) -> None:
    async with mcp_tools(specs_server) as tools:
        t = {tool.spec.name: tool for tool in tools}
        found = await t["search_specs"].handler({"query": "cancel order restock", "limit": 2})
        assert "[story US-11]" in found
        assert "[operation POST /api/orders/{order_id}/cancel]" in found
        assert "AC-08.3" in await t["get_story"].handler({"story_id": "us-08"})
        assert (await t["get_story"].handler({"story_id": "US-99"})).startswith("error:")
        cart = await t["get_openapi"].handler({"path_prefix": "/api/cart"})
        assert "POST /api/cart/items" in cart
        assert "/api/orders" not in cart
        assert await t["search_specs"].handler({"query": "zzzz"}) == "no matches"


def test_keyword_index_ranks_relevant_chunks_first() -> None:
    index = specs.KeywordIndex([
        specs.Chunk("A", "story", "discount codes and totals"),
        specs.Chunk("B", "story", "login with password"),
    ])  # fmt: skip
    assert [c.id for _, c in index.search("discount")] == ["A"]


def test_stdio_servers_never_inherit_llm_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PROOFLINE_LLM_API_KEY", "secret")
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "secret")
    monkeypatch.setenv("PROOFLINE_RUNNER_IMAGE", "runner:x")
    params = stdio_server(
        "proofline.mcp_servers.runner", {"PROOFLINE_MCP_MODE": "author"}, tmp_path
    )
    env = params.env or {}
    assert "PROOFLINE_LLM_API_KEY" not in env
    assert "AZURE_OPENAI_API_KEY" not in env
    assert env["PROOFLINE_RUNNER_IMAGE"] == "runner:x"
    assert env["PROOFLINE_MCP_MODE"] == "author"
    assert params.cwd == str(tmp_path)
    assert json.dumps(params.args) == '["-m", "proofline.mcp_servers.runner"]'


class SlowSandbox(FakeSandbox):
    """Records how many sandboxes run at the same time."""

    def __init__(self) -> None:
        super().__init__(failing={"test_b"})
        self.active = 0
        self.peak = 0

    async def __call__(self, request):  # type: ignore[no-untyped-def]
        import asyncio

        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.05)
        try:
            return await super().__call__(request)
        finally:
            self.active -= 1


def suite(root: Path, folders: int) -> None:
    for i in range(folders):
        folder = root / f"us0{i}"
        folder.mkdir(parents=True)
        (folder / f"test_us0{i}.py").write_text(
            "def test_a(api):\n    pass\ndef test_b(api):\n    pass\n"
        )


@pytest.mark.parametrize(("parallel", "peak"), [(1, 1), (2, 2), (8, 4)])
async def test_parallel_batches_respect_the_targets_limit(
    tmp_path: Path, parallel: int, peak: int
) -> None:
    sandbox = SlowSandbox()
    suite(tmp_path / "ws", folders=4)
    target = TARGET.model_copy(update={"parallel_batches": parallel})
    server = runner.build_server(
        mode="executor", workspace=tmp_path / "ws", artifacts=tmp_path / "art", target=target,
        run_id="r1", settings=Settings(), sandbox=sandbox,
    )  # fmt: skip
    result = SandboxResult.model_validate_json(await call_tool(server, "run_tests", {}))
    assert sandbox.peak == peak
    assert result.summary.total == 8
    assert result.summary.failed == 4
    if parallel > 1:
        assert len(sandbox.requests) == 4
        assert "us02.test_us02::test_a" in {c.node_id for c in result.cases}
    else:
        assert len(sandbox.requests) == 1


def test_merge_batches_keeps_ids_and_worst_outcome(tmp_path: Path) -> None:
    from proofline.runner.models import CaseResult, Outcome, RunSummary

    def batch(code: int | None, timed_out: bool = False) -> SandboxResult:
        cases = [CaseResult(node_id="test_x::test_a", name="test_a", classname="test_x",
                            outcome=Outcome.PASSED)]  # fmt: skip
        return SandboxResult(run_id="r", exit_code=code, timed_out=timed_out, cases=cases,
                             summary=RunSummary.of(cases, 1), artifacts_dir=tmp_path,
                             network_violations=1)  # fmt: skip

    merged = runner.merge_batches([("us01", batch(0)), ("us02", batch(1))], tmp_path, 2.0)
    assert [c.node_id for c in merged.cases] == ["us01.test_x::test_a", "us02.test_x::test_a"]
    assert merged.exit_code == 1
    assert merged.network_violations == 2
    timed = runner.merge_batches([("a", batch(0)), ("b", batch(None, True))], tmp_path, 1.0)
    assert timed.timed_out
    assert timed.exit_code is None


async def test_remote_sandbox_failures_name_their_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    class Unreachable:
        def __init__(self, **_: object) -> None: ...

        async def __call__(self, request: object) -> SandboxResult:
            raise httpx.ConnectTimeout("management.azure.com timed out")

    monkeypatch.setattr(runner, "AcaSandbox", Unreachable)
    settings = Settings(
        sandbox_backend="aca", api_internal_url="http://api", remote_sandbox_token="t",
        aca_job_id="/subscriptions/x/jobs/j",
    )  # fmt: skip
    (tmp_path / "ws").mkdir()
    server = runner.build_server(
        mode="executor", workspace=tmp_path / "ws", artifacts=tmp_path / "art", target=TARGET,
        run_id="r1", settings=settings,
    )  # fmt: skip
    with pytest.raises(ToolCallError, match=r"ConnectTimeout: management\.azure\.com timed out"):
        await call_tool(server, "run_tests", {})
