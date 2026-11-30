"""Shared fakes: an in-process sandbox and in-process MCP tool servers."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from proofline.config import Settings
from proofline.guardrails.targets import Target, TargetRegistry
from proofline.llm.budget import Budget
from proofline.llm.client import FakeLLMClient, LLMClient, Step
from proofline.llm.types import Message, ToolSpec
from proofline.mcp_servers import runner as runner_server
from proofline.mcp_servers import specs as specs_server
from proofline.orchestrator.engine import Engine
from proofline.orchestrator.runconfig import RunOptions, build_run_config
from proofline.runner.models import CaseResult, Outcome, RunSummary, SandboxResult
from proofline.runner.sandbox import SandboxRequest
from proofline.specs import StorySet, load_openapi, openapi_operations
from proofline.storage.models import Run
from proofline.storage.repo import Repository

_TEST = re.compile(r"^def (test_\w+)\(", re.MULTILINE)


@dataclass
class FakeSandbox:
    """Collect always succeeds; a run passes every test except names in ``failing``."""

    failing: set[str] = field(default_factory=set)
    requests: list[SandboxRequest] = field(default_factory=list)

    async def __call__(self, request: SandboxRequest) -> SandboxResult:
        self.requests.append(request)
        if "--collect-only" in request.pytest_args:
            return SandboxResult(run_id=request.run_id, exit_code=0,
                                 artifacts_dir=request.artifacts_dir)  # fmt: skip
        cases = []
        for path in sorted(request.tests_dir.rglob("test_*.py")):
            module = (
                path.relative_to(request.tests_dir).with_suffix("").as_posix().replace("/", ".")
            )
            for name in _TEST.findall(path.read_text()):
                outcome = Outcome.FAILED if name in self.failing else Outcome.PASSED
                cases.append(CaseResult(node_id=f"{module}::{name}", name=name,
                                        classname=module, outcome=outcome))  # fmt: skip
        return SandboxResult(
            run_id=request.run_id, exit_code=1 if self.failing else 0, cases=cases,
            summary=RunSummary.of(cases, 0.1), artifacts_dir=request.artifacts_dir,
        )  # fmt: skip


@dataclass
class InProcessServers:
    sandbox: FakeSandbox
    settings: Settings = field(default_factory=Settings)

    def runner(
        self, *, run: Run, mode: str, workspace: Path, artifacts: Path, target: Target
    ) -> MCPServer:
        return runner_server.build_server(
            mode=mode, workspace=workspace, artifacts=artifacts, target=target,  # type: ignore[arg-type]
            run_id=run.id, settings=self.settings, sandbox=self.sandbox,
        )  # fmt: skip

    def browser(self, *, run: Run, target: Target) -> MCPServer:
        return fake_browser()

    def specs(self, *, run: Run) -> MCPServer:
        stories = StorySet.load(Path(run.config["stories"]))
        operations = openapi_operations(load_openapi(Path(run.config["openapi"])))
        return specs_server.build_server(stories, operations)


PLAN = {
    "cases": [
        {"id": "TC-001", "story_id": "US-08", "criterion_id": "AC-08.3", "title": "rounding",
         "type": "api", "priority": "high", "steps": ["s"], "expected": "200 cents"},
        {"id": "TC-002", "story_id": "US-04", "criterion_id": "AC-04.2", "title": "404",
         "type": "api", "priority": "medium", "steps": ["s"], "expected": "404"},
        {"id": "TC-003", "story_id": "US-09", "criterion_id": "AC-09.5", "title": "button",
         "type": "ui", "priority": "low", "steps": ["s"], "expected": "disabled"},
    ]
}  # fmt: skip


SNAPSHOT = """### Page
- Page URL: http://shoplite:8000/cart
### Snapshot
```yaml
- main:
  - heading "Your cart" [level=1]
  - button "Place order" [disabled]
```"""

SITEMAP = {
    "pages": [
        {"route": "/cart", "title": "Cart", "requires_login": True, "purpose": "Review the cart",
         "elements": [{"role": "button", "name": "Place order", "note": "disabled when empty"}]},
    ],
    "flows": ["Log in: /login, textbox Email, textbox Password, button Log in"],
}  # fmt: skip


def agent_of(messages: Sequence[Message]) -> str:
    system = messages[0].content or ""
    if "You are the Explorer" in system:
        return "explorer"
    return "ui" if "UI Test Author" in system else "api"


def story_of(messages: Sequence[Message]) -> str:
    parts = (messages[1].content or "").split('label="user story"')
    segment = parts[1][:100] if len(parts) > 1 else ""
    return next(
        (s.lower().replace("-", "") for s in ("US-08", "US-04", "US-09") if s in segment), ""
    )


def author(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
    """Plays every agent after planning: Explorer, API Test Author, UI Test Author."""
    done = sum(1 for m in messages if m.role == "tool")
    if agent_of(messages) == "explorer":
        if done == 0:
            return FakeLLMClient.tool_call("browser_navigate", url="http://shoplite:8000/cart")
        if done == 1:
            return FakeLLMClient.tool_call("browser_snapshot")
        return json.dumps(SITEMAP)
    story = story_of(messages)
    case = {"us08": "001", "us04": "002", "us09": "003"}[story]
    module = f"test_{story}{'_ui' if agent_of(messages) == 'ui' else ''}.py"
    if done == 0:
        return FakeLLMClient.tool_call("get_story", story_id=story.upper().replace("US", "US-"))
    if done == 1:
        source = f"def test_tc{case}_x(api):\n    assert True\n"
        return FakeLLMClient.tool_call("write_test", path=module, content=source)
    if done == 2:
        return FakeLLMClient.tool_call("check_tests")
    return json.dumps({"files": [{"path": module, "case_ids": [f"TC-{case}"]}]})


def fake_browser() -> MCPServer:
    """Stands in for Playwright MCP. browser_evaluate exists to prove it is filtered out."""
    server = MCPServer("fake-playwright", log_level="CRITICAL")

    @server.tool()
    async def browser_navigate(url: str) -> str:
        """Navigate."""
        return f"### Page\n- Page URL: {url}"

    @server.tool()
    async def browser_snapshot() -> str:
        """Snapshot."""
        return SNAPSHOT

    @server.tool()
    async def browser_evaluate(function: str) -> str:
        """Run JavaScript (must never reach the Explorer)."""
        return "evaluated"

    return server


class ScriptedLLM:
    """Factory handing out FakeLLMClients that share one script and one call log."""

    def __init__(self, steps: list[Any], cost: float = 0.01) -> None:
        self.steps, self.cost, self.calls = steps, cost, 0

    def __call__(self, budget: Budget, config: dict[str, Any]) -> LLMClient:
        outer = self

        class Client(FakeLLMClient):
            async def complete(self, *args: Any, **kwargs: Any) -> Any:
                outer.calls += 1
                self._steps = [outer.steps.pop(0)] if outer.steps else []
                return await super().complete(*args, **kwargs)

        return Client([], budget=budget, cost_per_call=self.cost)


def make_engine_for(repo: Repository, registry: TargetRegistry, tmp_path: Path,
                    llm: ScriptedLLM, sandbox: FakeSandbox) -> Engine:  # fmt: skip
    return Engine(repo=repo, registry=registry, runs_dir=tmp_path / "runs", llm_factory=llm,
                  servers=InProcessServers(sandbox))  # fmt: skip


async def new_run(repo: Repository, registry: TargetRegistry, **options: Any) -> str:
    settings = Settings(llm_model="fake", _env_file=None)
    config = build_run_config(registry.get("shoplite"), settings, RunOptions(**options))
    config["parallel_authors"] = 1
    config["coverage_repair"] = False  # the scripted plan covers 3 criteria on purpose
    return (await repo.create_run("shoplite", config)).id
