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


def story_of(messages: Sequence[Message]) -> str:
    prompt = messages[1].content or ""
    return "us08" if "US-08" in prompt.split('label="user story"')[1][:100] else "us04"


def author(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
    """Plays the Test Author: look a story up, write a module, check it, answer."""
    story = story_of(messages)
    case = "001" if story == "us08" else "002"
    done = sum(1 for m in messages if m.role == "tool")
    if done == 0:
        return FakeLLMClient.tool_call("get_story", story_id=story.upper().replace("US", "US-"))
    if done == 1:
        source = f"def test_tc{case}_x(api):\n    assert True\n"
        return FakeLLMClient.tool_call("write_test", path=f"test_{story}.py", content=source)
    if done == 2:
        return FakeLLMClient.tool_call("check_tests")
    return json.dumps({"files": [{"path": f"test_{story}.py", "case_ids": [f"TC-{case}"]}]})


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
    return (await repo.create_run("shoplite", config)).id
