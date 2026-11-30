"""The run engine: drives one run through its states, persisting after every step.

Every step is idempotent with respect to what is already stored, which is what
makes resuming safe: a planned run is not re-planned, finished stories are not
re-authored, and test files are rebuilt from the database before execution.
LLM spend is written after every call, so a crash never loses cost data.
"""

from __future__ import annotations

import asyncio
import shutil
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml
from mcp import StdioServerParameters

from proofline.agents.author import AuthoredTests, author_tests
from proofline.agents.base import AgentError
from proofline.agents.explorer import TOOL_NAMES as EXPLORER_TOOLS
from proofline.agents.explorer import SiteMap, explore
from proofline.agents.planner import TestCase, TestPlan, plan_tests
from proofline.llm.budget import Budget, BudgetExceededError, BudgetLimits
from proofline.llm.client import LLMClient
from proofline.mcp_client import ServerSource, call_tool, mcp_tools, stdio_server
from proofline.orchestrator.states import TERMINAL, RunState
from proofline.report import ReportData, render
from proofline.runner.models import SandboxResult
from proofline.specs import StorySet, condense_openapi, load_openapi
from proofline.storage.models import Run, utcnow

if TYPE_CHECKING:
    from proofline.guardrails.targets import Target, TargetRegistry
    from proofline.storage.repo import Repository

LLMFactory = Callable[[Budget, dict[str, Any]], LLMClient]


class ToolServers(Protocol):
    def runner(
        self, *, run: Run, mode: str, workspace: Path, artifacts: Path, target: Target
    ) -> ServerSource: ...

    def specs(self, *, run: Run) -> ServerSource: ...

    def browser(self, *, run: Run, target: Target) -> ServerSource: ...


def browser_command(
    *, image: str, network: str, target: Target, docker: str = "docker"
) -> list[str]:
    """Playwright MCP in a throwaway container on the internal sandbox network.

    The browser can reach the app under test and nothing else (no route out);
    ``--allowed-origins`` adds a second, in-browser check. Pure, so it is unit-tested.
    """
    return [
        docker, "run", "-i", "--rm", "--label", "proofline.run=true",
        "--network", network, "--read-only",
        "--tmpfs", "/tmp:rw,size=256m,uid=1000,gid=1000",  # noqa: S108
        "--tmpfs", "/home/node:rw,size=64m,uid=1000,gid=1000",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--memory", "1g", "--pids-limit", "512", "--shm-size", "256m",
        image, "--isolated", "--image-responses", "omit",
        "--allowed-origins", target.url, "--timeout-navigation", "15000",
    ]  # fmt: skip


@dataclass
class StdioToolServers:
    """Production wiring: each server is a subprocess with a fixed scope."""

    targets_file: Path
    sandbox_network: str = "proofline-sandbox"
    playwright_mcp_image: str = "mcr.microsoft.com/playwright/mcp"
    docker_binary: str = "docker"

    def browser(self, *, run: Run, target: Target) -> ServerSource:
        command = browser_command(
            image=self.playwright_mcp_image, network=self.sandbox_network, target=target,
            docker=self.docker_binary,
        )  # fmt: skip
        return StdioServerParameters(command=command[0], args=command[1:])

    def runner(
        self, *, run: Run, mode: str, workspace: Path, artifacts: Path, target: Target
    ) -> ServerSource:
        return stdio_server(
            "proofline.mcp_servers.runner",
            {
                "PROOFLINE_MCP_MODE": mode,
                "PROOFLINE_MCP_WORKSPACE": str(workspace),
                "PROOFLINE_MCP_ARTIFACTS": str(artifacts),
                "PROOFLINE_MCP_TARGET": target.name,
                "PROOFLINE_MCP_TARGETS_FILE": str(self.targets_file.resolve()),
                "PROOFLINE_MCP_RUN_ID": run.id,
            },
            cwd=workspace,
        )

    def specs(self, *, run: Run) -> ServerSource:
        return stdio_server(
            "proofline.mcp_servers.specs",
            {
                "PROOFLINE_MCP_STORIES": run.config["stories"],
                "PROOFLINE_MCP_OPENAPI": run.config["openapi"],
            },
            cwd=Path(run.config["stories"]).parent,
        )


@dataclass
class _Inputs:
    stories: StorySet
    openapi_text: str


class Engine:
    def __init__(
        self,
        *,
        repo: Repository,
        registry: TargetRegistry,
        runs_dir: Path,
        llm_factory: LLMFactory,
        servers: ToolServers,
    ) -> None:
        self.repo = repo
        self.registry = registry
        self.runs_dir = runs_dir.resolve()
        self.llm_factory = llm_factory
        self.servers = servers

    # -- driving --------------------------------------------------------------

    async def drive(self, run_id: str) -> Run:
        """Advance the run until it reaches a terminal state. Safe to call again."""
        while True:
            run = await self.repo.get_run(run_id)
            state = RunState(run.state)
            if state in TERMINAL:
                return run
            if run.cancel_requested:
                await self.repo.transition(run_id, RunState.CANCELLED, reason="cancel requested")
                continue
            try:
                await self._step(run, state)
            except BudgetExceededError as exc:
                await self.repo.transition(run_id, RunState.STOPPED, reason=exc.reason)
            except ExceptionGroup as group:
                budget = group.subgroup(BudgetExceededError)
                if budget is not None:
                    first = budget.exceptions[0]
                    reason = first.reason if isinstance(first, BudgetExceededError) else str(first)
                    await self.repo.transition(run_id, RunState.STOPPED, reason=reason)
                else:
                    await self._fail(run_id, group)
            except Exception as exc:
                await self._fail(run_id, exc)

    async def _fail(self, run_id: str, exc: BaseException) -> None:
        detail = "".join(traceback.format_exception(exc))[-4000:]
        await self.repo.record(run_id, "error", traceback=detail)
        await self.repo.transition(
            run_id, RunState.FAILED, reason=f"{type(exc).__name__}: {str(exc)[:500]}"
        )

    async def _step(self, run: Run, state: RunState) -> None:
        steps = {
            RunState.QUEUED: self._start,
            RunState.PLANNING: self._plan,
            RunState.EXPLORING: self._explore,
            RunState.AUTHORING: self._author,
            RunState.EXECUTING: self._execute,
            RunState.REPORTING: self._report,
        }
        await steps[state](run)

    # -- helpers ----------------------------------------------------------------

    def run_dir(self, run: Run) -> Path:
        return self.runs_dir / run.id

    def _target(self, run: Run) -> Target:
        return self.registry.get(run.target)

    def _inputs(self, run: Run) -> _Inputs:
        stories = StorySet.load(Path(run.config["stories"]))
        openapi = condense_openapi(load_openapi(Path(run.config["openapi"])))
        return _Inputs(stories, openapi)

    def _budget(self, run: Run) -> Budget:
        cfg = run.config

        async def persist(agent: str, usd: float) -> None:
            await self.repo.add_cost(run.id, agent, usd)

        return Budget(
            BudgetLimits(
                max_usd=cfg["max_usd"],
                max_seconds=cfg["max_minutes"] * 60,
                max_tool_calls_per_turn=cfg.get("max_tool_calls_per_turn", 40),
            ),
            spent_usd=run.cost_usd,
            started_at=run.started_at,
            on_charge=persist,
        )

    # -- steps --------------------------------------------------------------------

    async def _start(self, run: Run) -> None:
        self._target(run)  # refuse unregistered targets before spending anything
        await self.repo.transition(run.id, RunState.PLANNING)

    async def _plan(self, run: Run) -> None:
        if run.plan is None:
            budget = self._budget(run)
            budget.check()
            inputs = self._inputs(run)
            client = self.llm_factory(budget, run.config)
            result = await plan_tests(
                client, budget, inputs.stories, inputs.openapi_text,
                repair_coverage=run.config.get("coverage_repair", True),
            )  # fmt: skip
            await self.repo.update_run(run.id, plan=result.output.model_dump())
            run.plan = result.output.model_dump()
        plan = TestPlan.model_validate(run.plan)
        await self.repo.transition(run.id, RunState.EXPLORING, cases=len(plan.cases))

    async def _explore(self, run: Run) -> None:
        assert run.plan is not None
        ui_cases = [c for c in TestPlan.model_validate(run.plan).cases if c.type == "ui"]
        if not ui_cases or run.sitemap is not None:
            await self.repo.transition(run.id, RunState.AUTHORING, explored=bool(run.sitemap))
            return
        budget = self._budget(run)
        budget.check()
        inputs = self._inputs(run)
        target = self._target(run)
        try:
            async with mcp_tools(
                self.servers.browser(run=run, target=target), allow=EXPLORER_TOOLS
            ) as tools:
                result = await explore(
                    client=self.llm_factory(budget, run.config), budget=budget,
                    base_url=target.url, test_data=yaml.safe_dump(inputs.stories.test_data),
                    cases=ui_cases, tools=tools,
                )  # fmt: skip
        except AgentError as exc:
            # UI stories are then marked failed during authoring; API work goes on.
            await self.repo.record(run.id, "exploration_failed", error=str(exc))
            await self.repo.transition(run.id, RunState.AUTHORING, explored=False)
            return
        await self.repo.update_run(run.id, sitemap=result.output.model_dump())
        await self.repo.transition(
            run.id, RunState.AUTHORING, explored=True, pages=len(result.output.pages)
        )

    async def _author(self, run: Run) -> None:
        assert run.plan is not None
        plan = TestPlan.model_validate(run.plan)
        inputs = self._inputs(run)
        done = await self.repo.story_status(run.id)
        work = {s: c for s, c in plan.by_story("api").items()}
        work |= {f"{s}:ui": c for s, c in plan.by_story("ui").items()}
        pending = {key: cases for key, cases in work.items() if key not in done}
        if pending:
            budget = self._budget(run)
            budget.check()
            client = self.llm_factory(budget, run.config)
            semaphore = asyncio.Semaphore(run.config.get("parallel_authors", 3))
            test_data = yaml.safe_dump(inputs.stories.test_data)

            async def one(key: str, cases: list[TestCase]) -> None:
                async with semaphore:
                    await self._author_story(run, key, cases, inputs, test_data, client, budget)

            async with asyncio.TaskGroup() as group:
                for key, cases in pending.items():
                    group.create_task(one(key, cases))
        files = await self.repo.test_files(run.id)
        await self.repo.transition(run.id, RunState.EXECUTING, files=len(files))

    async def _author_story(
        self,
        run: Run,
        key: str,
        cases: list[TestCase],
        inputs: _Inputs,
        test_data: str,
        client: LLMClient,
        budget: Budget,
    ) -> None:
        story_id, _, kind = key.partition(":")
        folder = story_id.lower().replace("-", "") + ("_ui" if kind == "ui" else "")
        sitemap_text: str | None = None
        if kind == "ui":
            if run.sitemap is None:
                await self.repo.save_story(run.id, key, files={}, case_ids={},
                                           error="no site map (exploration failed)")  # fmt: skip
                return
            sitemap_text = SiteMap.model_validate(run.sitemap).as_text()
        workspace = self.run_dir(run) / "workspace" / folder
        shutil.rmtree(workspace, ignore_errors=True)  # a half-written story starts over
        workspace.mkdir(parents=True)
        runner = self.servers.runner(
            run=run, mode="author", workspace=workspace,
            artifacts=self.run_dir(run) / "artifacts" / folder, target=self._target(run),
        )  # fmt: skip
        try:
            async with (
                mcp_tools(runner, allow={"write_test", "check_tests"}) as runner_tools,
                mcp_tools(self.servers.specs(run=run)) as spec_tools,
            ):
                result = await author_tests(
                    client=client, budget=budget, cases=cases,
                    story_text=inputs.stories.story_text(story_id),
                    openapi_text=inputs.openapi_text, test_data=test_data,
                    tools=[*runner_tools, *spec_tools], sitemap_text=sitemap_text,
                )  # fmt: skip
        except AgentError as exc:
            await self.repo.save_story(run.id, key, files={}, case_ids={}, error=str(exc))
            return
        files = {
            f"{folder}/{p.relative_to(workspace).as_posix()}": p.read_text(encoding="utf-8")
            for p in sorted(workspace.rglob("test_*.py"))
        }
        await self.repo.save_story(
            run.id, key, files=files, case_ids=_case_map(result.output, folder)
        )

    async def _execute(self, run: Run) -> None:
        files = await self.repo.test_files(run.id)
        suite = self.run_dir(run) / "suite"
        shutil.rmtree(suite, ignore_errors=True)
        for path, content in files.items():
            target = suite / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        suite.mkdir(parents=True, exist_ok=True)
        runner = self.servers.runner(
            run=run, mode="executor", workspace=suite,
            artifacts=self.run_dir(run) / "artifacts" / "suite", target=self._target(run),
        )  # fmt: skip
        raw = await call_tool(runner, "run_tests", {})
        execution = SandboxResult.model_validate_json(raw)
        await self.repo.update_run(run.id, execution=execution.model_dump(mode="json"))
        await self.repo.transition(
            run.id, RunState.REPORTING, passed=execution.summary.passed,
            failed=execution.summary.failed + execution.summary.errors,
        )  # fmt: skip

    async def _report(self, run: Run) -> None:
        inputs = self._inputs(run)
        work = await self.repo.story_status(run.id)
        files = await self.repo.test_files(run.id)
        data = ReportData(
            run_id=run.id, target=run.target, model=run.config.get("model", "?"),
            state=RunState.COMPLETED, cost_usd=run.cost_usd,
            cost_by_agent=dict(run.cost_by_agent or {}), llm_calls=run.llm_calls,
            started_at=run.started_at, finished_at=utcnow(),
            plan=TestPlan.model_validate(run.plan) if run.plan else None, files=sorted(files),
            author_failures={s: w.error or "" for s, w in work.items() if w.status == "failed"},
            execution=SandboxResult.model_validate(run.execution) if run.execution else None,
        )  # fmt: skip
        report = render(data, inputs.stories)
        await self.repo.update_run(run.id, report=report)
        run_dir = self.run_dir(run)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "report.md").write_text(report, encoding="utf-8")
        await self.repo.transition(run.id, RunState.COMPLETED)


def _case_map(authored: AuthoredTests, folder: str) -> dict[str, list[str]]:
    return {f"{folder}/{f.path}": f.case_ids for f in authored.files}
