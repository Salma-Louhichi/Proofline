"""The run engine: drives one run through its states, persisting after every step.

Every step is idempotent with respect to what is already stored, which is what
makes resuming safe: a planned run is not re-planned, finished stories are not
re-authored, and test files are rebuilt from the database before execution.
LLM spend is written after every call, so a crash never loses cost data.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import yaml
from mcp import StdioServerParameters
from mcp.shared.exceptions import MCPError

from proofline import adapt, history, notify, tenancy
from proofline.agents.author import AuthoredTests, author_tests, repair_test
from proofline.agents.base import AgentError
from proofline.agents.explorer import TOOL_NAMES as EXPLORER_TOOLS
from proofline.agents.explorer import SiteMap, explore
from proofline.agents.planner import TestCase, TestPlan, plan_tests
from proofline.agents.triage import (
    HUMAN_THRESHOLD,
    TRIAGE_TOOLS,
    FailureContext,
    Verdict,
    analyse,
    draft_report,
    render_bug_body,
)
from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import Target
from proofline.llm.budget import Budget, BudgetExceededError, BudgetLimits
from proofline.llm.client import LLMClient
from proofline.llm.pricing import PriceTable
from proofline.llm.types import Usage
from proofline.mcp_client import ServerSource, ToolCallError, call_tool, mcp_tools, stdio_server
from proofline.orchestrator.states import PARKED, TERMINAL, RunState
from proofline.projects import open_access
from proofline.rag.chunks import Chunk, build_chunks, corpus_key
from proofline.rag.search import HybridSearch
from proofline.rag.store import JsonFileStore
from proofline.report import ReportData, case_id_of, failures, render
from proofline.runner.models import CaseResult, Outcome, SandboxResult, is_safe_node
from proofline.runner.network import RunNetworks, network_name
from proofline.sealing import SealingError, unseal
from proofline.specs import StorySet, condense_openapi, load_openapi, openapi_operations
from proofline.storage.models import Organization, Project, utcnow
from proofline.telemetry import tracer
from proofline.triage import contract, evidence, memory
from proofline.triage.rules import RERUNS, RuleVerdict, from_message, from_reruns

if TYPE_CHECKING:
    from proofline.config import Settings
    from proofline.guardrails.targets import TargetRegistry
    from proofline.rag.embeddings import Embedder
    from proofline.rag.store import VectorStore
    from proofline.storage.models import Failure, Run
    from proofline.storage.repo import Repository

LLMFactory = Callable[[Budget, dict[str, Any]], LLMClient]


NO_SITE_MAP = (
    "(no site map: nobody explored the interface. Write the tests from the user story and "
    'test data. Open only page addresses written there; otherwise start at "/" and follow '
    "links and buttons by their visible names. Sign in through the login form, never by "
    "setting tokens or storage.)"
)


class TargetUnreachableError(RuntimeError):
    """Every test failed to reach the application: the run cannot say anything."""


# Steps that start sandbox containers or the browser, so need the run's network.
_SANDBOX_STATES = frozenset(
    {RunState.EXPLORING, RunState.AUTHORING, RunState.EXECUTING, RunState.TRIAGING}
)


class ToolServers(Protocol):
    def runner(
        self,
        *,
        run: Run,
        mode: str,
        workspace: Path,
        artifacts: Path,
        target: Target,
        access: str | None = None,
    ) -> ServerSource: ...

    def specs(self, *, run: Run) -> ServerSource: ...

    def browser(self, *, run: Run, target: Target) -> ServerSource: ...

    def tracker(
        self, *, run: Run, target: Target, output: Path, token: str | None = None
    ) -> ServerSource: ...


def browser_command(
    *, image: str, network: str, target: Target, docker: str = "docker"
) -> list[str]:
    """Playwright MCP in a throwaway container on the internal sandbox network.

    The browser can reach the app under test and nothing else (no route out);
    ``--allowed-origins`` adds a second, in-browser check. Pure, so it is unit-tested.
    """
    return [
        docker,
        "run",
        "-i",
        "--rm",
        "--label",
        "proofline.run=true",
        "--network",
        network,
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=256m,uid=1000,gid=1000",  # noqa: S108
        "--tmpfs",
        "/home/node:rw,size=64m,uid=1000,gid=1000",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        "1g",
        "--pids-limit",
        "512",
        "--shm-size",
        "256m",
        image,
        "--isolated",
        "--image-responses",
        "omit",
        "--allowed-origins",
        target.url,
        "--timeout-navigation",
        "15000",
    ]


@dataclass
class StdioToolServers:
    """Production wiring: each server is a subprocess with a fixed scope."""

    targets_file: Path
    sandbox_network: str = "proofline-sandbox"
    playwright_mcp_image: str = "mcr.microsoft.com/playwright/mcp"
    docker_binary: str = "docker"
    # One network per run (runner/network.py) instead of the shared sandbox network.
    per_run_network: bool = False
    approval_public_key: str | None = None
    # PROOFLINE_EMBEDDING_BASE_URL / _API_KEY / _MODEL for query embeddings in specs-mcp
    embedding: dict[str, str] | None = None

    def tracker(
        self, *, run: Run, target: Target, output: Path, token: str | None = None
    ) -> ServerSource:
        """The only process that gets tracker tokens (PROOFLINE_TRACKER_* variables)."""
        if not self.approval_public_key:
            raise RuntimeError("PROOFLINE_APPROVAL_PUBLIC_KEY is not configured")
        output.mkdir(parents=True, exist_ok=True)
        project = "target" in run.config  # a customer's project, not a registered target
        return stdio_server(
            "proofline.mcp_servers.tracker",
            {
                **({"PROOFLINE_TRACKER_SCOPE": "project"} if project else {}),
                **({"PROOFLINE_TRACKER_TOKEN": token} if token else {}),
                "PROOFLINE_MCP_RUN_ID": run.id,
                "PROOFLINE_MCP_OUTPUT": str(output),
                "PROOFLINE_TRACKER_PUBLIC_KEY": self.approval_public_key,
                "PROOFLINE_TRACKER_CONFIG": target.tracker.model_dump_json(),
            },
            cwd=output,
            inherit_prefixes=("PROOFLINE_TRACKER_",),
        )

    def network(self, run: Run) -> str:
        return network_name(run.id) if self.per_run_network else self.sandbox_network

    def browser(self, *, run: Run, target: Target) -> ServerSource:
        command = browser_command(
            image=self.playwright_mcp_image,
            network=self.network(run),
            target=target,
            docker=self.docker_binary,
        )
        return StdioServerParameters(command=command[0], args=command[1:])

    def runner(
        self,
        *,
        run: Run,
        mode: str,
        workspace: Path,
        artifacts: Path,
        target: Target,
        access: str | None = None,
    ) -> ServerSource:
        return stdio_server(
            "proofline.mcp_servers.runner",
            {
                **({"PROOFLINE_MCP_ACCESS": access} if access else {}),
                "PROOFLINE_MCP_MODE": mode,
                "PROOFLINE_MCP_WORKSPACE": str(workspace),
                "PROOFLINE_MCP_ARTIFACTS": str(artifacts),
                # The exact target definition, fixed by the launcher (also covers targets
                # registered at runtime, such as benchmark variants).
                "PROOFLINE_MCP_TARGET_JSON": target.model_dump_json(),
                "PROOFLINE_MCP_RUN_ID": run.id,
                "PROOFLINE_SANDBOX_NETWORK": self.network(run),
            },
            cwd=workspace,
            # Remote sandbox (Azure): its API token, job id and the managed identity.
            inherit_prefixes=(
                "PROOFLINE_REMOTE_",
                "PROOFLINE_ACA_",
                "PROOFLINE_API_INTERNAL",
                "IDENTITY_",
                "AZURE_CLIENT_ID",
                "MSI_",
            ),
        )

    def specs(self, *, run: Run) -> ServerSource:
        env = {
            "PROOFLINE_MCP_STORIES": run.config["stories"],
            "PROOFLINE_MCP_OPENAPI": run.config["openapi"],
        }
        index_file = run.config.get("index_file")
        if index_file and self.embedding is not None:
            env |= {"PROOFLINE_MCP_INDEX_FILE": index_file, **self.embedding}
        return stdio_server(
            "proofline.mcp_servers.specs", env, cwd=Path(run.config["stories"]).parent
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
        embedder: Embedder | None = None,
        vector_store: VectorStore | None = None,
        prices: PriceTable | None = None,
        networks: RunNetworks | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings  # opens sealed test credentials (sealing.py)
        self.networks = networks
        self.embedder = embedder
        self.vector_store = vector_store
        self.prices = prices or PriceTable.load()
        self.repo = repo
        self.registry = registry
        self.runs_dir = runs_dir.resolve()
        self.llm_factory = llm_factory
        self.servers = servers

    # -- driving --------------------------------------------------------------

    async def drive(self, run_id: str) -> Run:
        """Advance the run until it reaches a terminal state. Safe to call again.

        The run is driven in its organization's scope (tenancy.py): every read and
        write the steps make is confined to that organization."""
        org = (await self.repo.get_run(run_id)).org_id
        with tenancy.acting_for(org), tracer().start_as_current_span("run") as span:
            span.set_attribute("proofline.org_id", org)
            span.set_attribute("proofline.run_id", run_id)
            before = (await self.repo.get_run(run_id)).state
            try:
                run = await self._drive(run_id)
                if run.state != before and run.state in notify.WORTH_A_MESSAGE:
                    await self._notify(run)
            finally:
                # Stopped, finished or waiting for a human: nothing runs until the
                # next drive, which builds the network again.
                if self.networks is not None:
                    await self.networks.remove(run_id)
            span.set_attribute("proofline.target", run.target)
            span.set_attribute("proofline.state", run.state)
            span.set_attribute("proofline.cost_usd", run.cost_usd)
            span.set_attribute("proofline.llm_calls", run.llm_calls)
            return run

    async def _drive(self, run_id: str) -> Run:
        while True:
            run = await self.repo.get_run(run_id)
            state = RunState(run.state)
            if state in TERMINAL or state in PARKED:
                return run  # parked runs wait for a human; the API moves them on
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
        reason = (
            str(exc)
            if isinstance(exc, TargetUnreachableError)
            else (f"{type(exc).__name__}: {exc}")
        )
        await self.repo.transition(run_id, RunState.FAILED, reason=reason[:500])

    async def _step(self, run: Run, state: RunState) -> None:
        steps = {
            RunState.QUEUED: self._start,
            RunState.INDEXING: self._index,
            RunState.PLANNING: self._plan,
            RunState.EXPLORING: self._explore,
            RunState.AUTHORING: self._author,
            RunState.EXECUTING: self._execute,
            RunState.TRIAGING: self._triage,
            RunState.REPORTING: self._report,
            RunState.PUBLISHING: self._publish,
        }
        self._materialize(run)
        if self.networks is not None and state in _SANDBOX_STATES:
            await self.networks.ensure(
                run_id=run.id,
                org_id=run.org_id,
                target=self._target(run),
                # a project's app is reached through a gateway, unless it is the sample
                registered="target" not in run.config or run.config.get("sample") is True,
            )
        with tracer().start_as_current_span(f"step.{state}") as span:
            span.set_attribute("proofline.run_id", run.id)
            await steps[state](run)

    # -- helpers ----------------------------------------------------------------

    async def _note_injections(self, run: Run, agent: str, snippets: list[str]) -> None:
        """Instruction-like text inside data is logged (and counted by the benchmark)."""
        if snippets:
            await self.repo.record(
                run.id,
                "injection_detected",
                agent=agent,
                count=len(snippets),
                snippets=[s[:200] for s in snippets[:5]],
            )

    def run_dir(self, run: Run) -> Path:
        return self.runs_dir / run.id

    def _target(self, run: Run) -> Target:
        """A project's run carries its frozen target; others use the registry."""
        if "target" in run.config:
            return Target.model_validate(run.config["target"])
        return self.registry.get(run.target)

    _INPUT_FILES = (("stories", "stories.yaml"), ("openapi", "openapi.json"))

    def _materialize(self, run: Run) -> None:
        """Write a project run's frozen inputs into its folder (once, on any worker)
        and point the run's config at them, like a registered target's files."""
        inputs = run.config.get("inputs")
        if not inputs:
            return
        folder = self.run_dir(run) / "inputs"
        paths: dict[str, str] = {}
        for key, filename in self._INPUT_FILES:
            path = folder / filename
            if not path.exists():
                folder.mkdir(parents=True, exist_ok=True)
                path.write_text(inputs[key], encoding="utf-8")
            paths[key] = str(path)
        run.config = {**run.config, **paths}

    def _inputs(self, run: Run) -> _Inputs:
        stories = StorySet.load(Path(run.config["stories"]))
        openapi = condense_openapi(load_openapi(Path(run.config["openapi"])))
        return _Inputs(stories, openapi)

    async def _notify(self, run: Run) -> None:
        """Tell the organization's chat; a message that fails is noted, nothing more."""
        if self.settings is None:
            return
        async with self.repo.session() as s:
            org = await s.get(Organization, run.org_id)
        if org is None or not org.notify_sealed or org.notify_kind not in ("slack", "teams"):
            return
        bugs = len(await self.repo.bug_reports(run.id))
        known = sum(1 for f in await self.repo.failures(run.id) if f.status == "known")
        message = notify.message_for(run, org.name, self.settings.public_url or "", bugs, known)
        if message is None:
            return
        try:
            url = unseal(self.settings, org.notify_sealed, org_id=org.id)
            await notify.send(notify.check_webhook(org.notify_kind, url), url, message)
        except (httpx.HTTPError, notify.NotifyError, SealingError) as exc:
            await self.repo.record(
                run.id, "notify_failed", error=f"{type(exc).__name__}: {exc}"[:300]
            )

    async def _tracker_token(self, run: Run) -> str | None:
        """The project's tracker token, opened only to hand to tracker-mcp."""
        if run.project_id is None or self.settings is None or "target" not in run.config:
            return None
        async with self.repo.session() as s:
            project = await s.get(Project, run.project_id)
        if project is None or not project.tracker_sealed:
            return None
        return unseal(self.settings, project.tracker_sealed, org_id=project.org_id)

    async def _access(self, run: Run) -> str | None:
        """The project's test credentials, opened only to hand to the executor."""
        if not run.config.get("access") or run.project_id is None or self.settings is None:
            return None
        async with self.repo.session() as s:
            project = await s.get(Project, run.project_id)
        access = open_access(self.settings, project) if project is not None else None
        return access.model_dump_json() if access is not None else None

    def _broken(self, run: Run, case: CaseResult | None) -> RuleVerdict | None:
        """Whether code can tell that the test, not the application, is wrong."""
        if case is None:
            return None
        pages = Path(run.config["stories"]).read_text(encoding="utf-8")
        if run.sitemap is not None:
            pages += SiteMap.model_validate(run.sitemap).as_text()
        criterion_id = self._criterion_of(run, case)
        criterion = self._inputs(run).stories.criteria.get(criterion_id or "")
        return contract.check(
            case,
            self._contract(run),
            self._target(run).url,
            pages,
            criterion.text if criterion else "",
        )

    def _contract(self, run: Run) -> dict[str, Any]:
        """The full OpenAPI document (not the condensed one the agents read)."""
        loaded: dict[str, Any] = load_openapi(Path(run.config["openapi"]))
        return loaded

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
        target = self._target(run)  # refuse unregistered targets before spending anything
        if "target" in run.config:  # a project's run, even if the project is gone
            await self._check_project(run, target)
        await self.repo.transition(run.id, RunState.INDEXING)

    async def _check_project(self, run: Run, target: Target) -> None:
        """The project must still exist and its domain still be verified for this host."""
        project = None
        if run.project_id is not None:
            async with self.repo.session() as s:
                project = await s.get(Project, run.project_id)
        if project is None:
            raise PolicyViolation("the run's project was deleted")
        if project.verified_at is None or project.verified_host != target.host:
            raise PolicyViolation(
                f"the domain {target.host} is not verified for project '{project.slug}'"
            )

    def _chunks(self, run: Run) -> list[Chunk]:
        stories = StorySet.load(Path(run.config["stories"]))
        operations = openapi_operations(load_openapi(Path(run.config["openapi"])))
        return build_chunks(stories, operations)

    async def _index(self, run: Run) -> None:
        """Embed stories and operations once per corpus (cached by content hash)."""
        if run.config.get("spec_context", "rag") != "rag":
            await self.repo.transition(run.id, RunState.PLANNING, indexed=False)
            return
        if self.embedder is None or self.vector_store is None:
            config = {**run.config, "spec_context": "full"}
            await self.repo.update_run(run.id, config=config)
            await self.repo.transition(
                run.id, RunState.PLANNING, indexed=False, reason="no embedding model configured"
            )
            return
        chunks = self._chunks(run)
        key = corpus_key(chunks, self.embedder.model)
        cached = await self.vector_store.exists(key)
        fresh: tuple[list[Chunk], list[list[float]]] | None = None
        if not cached:
            before = getattr(self.embedder, "tokens_used", 0)
            vectors = await self.embedder.embed([c.text for c in chunks])
            await self.vector_store.upsert(key, chunks, vectors)
            fresh = (chunks, vectors)
            used = getattr(self.embedder, "tokens_used", 0) - before
            if used:
                try:
                    usd = self.prices.cost(self.embedder.model, Usage(prompt_tokens=used))
                except KeyError:
                    usd = 0.0
                await self.repo.add_cost(run.id, "embeddings", usd)
        # specs-mcp reads a file export, so it never needs database credentials.
        export = self.runs_dir / "index" / f"{key}.json"
        if not export.exists():
            # Fresh vectors are written directly: a search service may not return
            # documents it indexed a moment ago (Azure AI Search is near real time).
            if fresh is None:
                rows = await self.vector_store.export(key)
                if not rows:
                    raise RuntimeError(f"index {key} exists but returned no documents")
                fresh = ([c for c, _ in rows], [v for _, v in rows])
            await JsonFileStore(export.parent).upsert(key, *fresh)
        config = {**run.config, "index": key, "index_file": str(export)}
        await self.repo.update_run(run.id, config=config)
        await self.repo.transition(
            run.id, RunState.PLANNING, indexed=True, cached=cached, chunks=len(chunks)
        )

    async def _relevant_operations(
        self, run: Run, query: str, limit: int = 8, named_in: str = ""
    ) -> str:
        """RAG: the API operations most relevant to a story, instead of the whole spec.

        Operations the story or the test data name outright (a reset endpoint, say) are
        always included: search ranks by the story and would miss them, and a test that
        calls an operation it was not shown has to guess what it answers."""
        searcher = HybridSearch(
            self._chunks(run),
            store=self.vector_store,
            embedder=self.embedder,
            index=run.config.get("index"),
        )
        hits = await searcher.search(query, limit, kind="operation")
        found = [c.text for _, c in hits]
        for key, text in openapi_operations(load_openapi(Path(run.config["openapi"]))):
            path = re.escape(key.split(" ", 1)[1])
            if re.search(rf"{path}(?![\w/{{-])", f"{query}\n{named_in}") and text not in found:
                found.append(text)
        return "\n\n".join(found)

    async def _plan(self, run: Run) -> None:
        source = run.config.get("reuse_suite_from")
        if source and run.plan is None:
            # Benchmark variants replay a suite generated (and repaired) on the clean app.
            await self.repo.copy_suite(source, run.id)
            run = await self.repo.get_run(run.id)
        if run.plan is None:
            carry = None
            if not source and not run.config.get("benchmark"):
                previous = await history.previous_run(self.repo, run)
                carry = await adapt.carry_over(self.repo, run, previous)
            inputs = self._inputs(run)
            stories = inputs.stories
            if carry is not None:
                # Unchanged stories keep the previous run's cases and tests.
                stories = stories.model_copy(
                    update={"stories": [s for s in stories.stories if s.id not in carry.unchanged]}
                )
            cases = list(carry.cases) if carry else []
            if stories.stories:
                budget = self._budget(run)
                budget.check()
                result = await plan_tests(
                    self.llm_factory(budget, run.config),
                    budget,
                    stories,
                    "" if run.config.get("spec_context") == "none" else inputs.openapi_text,
                    repair_coverage=run.config.get("coverage_repair", True),
                )
                planned = result.output.cases
                cases += adapt.renumber(planned, carry.next_number) if carry else planned
            new_plan = TestPlan(cases=cases).model_dump()
            if carry is not None:
                await self.repo.copy_stories(carry.source, run.id, carry.work_keys)
                await self.repo.record(
                    run.id, "suite_adapted", source=carry.source, reused=carry.unchanged,
                    planned=[s.id for s in stories.stories],
                )  # fmt: skip
            await self.repo.update_run(run.id, plan=new_plan)
            run.plan = new_plan
        plan = TestPlan.model_validate(run.plan)
        nxt = RunState.PLAN_REVIEW if run.config.get("plan_review") else RunState.EXPLORING
        await self.repo.transition(run.id, nxt, cases=len(plan.cases))

    async def _explore(self, run: Run) -> None:
        assert run.plan is not None
        ui_cases = [c for c in TestPlan.model_validate(run.plan).cases if c.type == "ui"]
        # Only the worker knows whether it has Docker for the browser (Azure does not):
        # the web app that created the run may not (ADR-012).
        no_browser = self.settings is not None and self.settings.sandbox_backend != "docker"
        explore_it = run.config.get("explore", True) and not no_browser
        if not ui_cases or run.sitemap is not None or not explore_it:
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
                    client=self.llm_factory(budget, run.config),
                    budget=budget,
                    base_url=target.url,
                    test_data=yaml.safe_dump(inputs.stories.test_data),
                    cases=ui_cases,
                    tools=tools,
                )
        except (BudgetExceededError, PolicyViolation):
            raise
        except (AgentError, MCPError, OSError, ExceptionGroup) as exc:
            # The browser could not start or gave up (no Docker on Azure, an image
            # pull, a crash). UI tests are then written from the stories alone, as
            # with explore: false; API work goes on. Never the whole run.
            await self.repo.record(
                run.id, "exploration_failed", error=f"{type(exc).__name__}: {exc}"
            )
            await self.repo.transition(run.id, RunState.AUTHORING, explored=False)
            return
        await self._note_injections(run, "explorer", result.injections)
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
        if kind == "ui" and run.sitemap is None:
            sitemap_text = NO_SITE_MAP
        elif kind == "ui":
            sitemap_text = SiteMap.model_validate(run.sitemap).as_text()
        context = run.config.get("spec_context", "full")
        if context == "rag":
            query = inputs.stories.story_text(story_id) + "\n" + "\n".join(c.title for c in cases)
            openapi_text = await self._relevant_operations(run, query, named_in=test_data)
        elif context == "none":
            openapi_text = "(not provided)"
        else:
            openapi_text = inputs.openapi_text
        spec_allow = None if context != "none" else set[str]()
        workspace = self.run_dir(run) / "workspace" / folder
        shutil.rmtree(workspace, ignore_errors=True)  # a half-written story starts over
        workspace.mkdir(parents=True)
        runner = self.servers.runner(
            run=run,
            mode="author",
            workspace=workspace,
            artifacts=self.run_dir(run) / "artifacts" / folder,
            target=self._target(run),
        )
        try:
            async with (
                mcp_tools(runner, allow={"write_test", "check_tests"}) as runner_tools,
                mcp_tools(self.servers.specs(run=run), allow=spec_allow) as spec_tools,
            ):
                result = await author_tests(
                    client=client,
                    budget=budget,
                    cases=cases,
                    story_text=inputs.stories.story_text(story_id),
                    openapi_text=openapi_text,
                    test_data=test_data,
                    tools=[*runner_tools, *spec_tools],
                    sitemap_text=sitemap_text,
                    signed_in=bool(run.config.get("access")),
                )
        except AgentError as exc:
            await self.repo.save_story(run.id, key, files={}, case_ids={}, error=str(exc))
            return
        await self._note_injections(run, f"author {key}", result.injections)
        files = {
            f"{folder}/{p.relative_to(workspace).as_posix()}": p.read_text(encoding="utf-8")
            for p in sorted(workspace.rglob("test_*.py"))
        }
        await self.repo.save_story(
            run.id, key, files=files, case_ids=_case_map(result.output, folder)
        )

    async def _materialize_suite(self, run: Run) -> Path:
        """Rebuild the suite folder from the database, the source of truth."""
        files = await self.repo.test_files(run.id)
        suite = self.run_dir(run) / "suite"
        shutil.rmtree(suite, ignore_errors=True)
        for path, content in files.items():
            target = suite / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        suite.mkdir(parents=True, exist_ok=True)
        return suite

    async def _run_suite(
        self, run: Run, suite: Path, select: list[str] | None = None, label: str = "suite"
    ) -> SandboxResult:
        runner = self.servers.runner(
            run=run,
            mode="executor",
            workspace=suite,
            artifacts=self.run_dir(run) / "artifacts" / label,
            target=self._target(run),
            access=await self._access(run),
        )
        with tracer().start_as_current_span("sandbox.run") as span:
            span.set_attribute("proofline.batch", label)
            span.set_attribute("proofline.selected", len(select or []))
            raw = await call_tool(runner, "run_tests", {"select": select} if select else {})
            result = SandboxResult.model_validate_json(raw)
            span.set_attribute("proofline.tests", result.summary.total)
            span.set_attribute("proofline.failed", result.summary.failed + result.summary.errors)
        return result

    async def _execute(self, run: Run) -> None:
        suite = await self._materialize_suite(run)
        execution = await self._run_suite(run, suite)
        await self.repo.update_run(run.id, execution=execution.model_dump(mode="json"))
        await self.repo.transition(
            run.id,
            RunState.TRIAGING,
            passed=execution.summary.passed,
            failed=execution.summary.failed + execution.summary.errors,
        )

    # -- triage -------------------------------------------------------------------

    async def _triage(self, run: Run) -> None:
        execution = SandboxResult.model_validate(run.execution) if run.execution else None
        by_node = {c.node_id: c for c in execution.cases} if execution else {}
        rows = await self.repo.failures(run.id)
        if not rows and execution is not None:
            for case in failures(execution):
                await self.repo.add_failure(
                    run.id,
                    node_id=case.node_id,
                    case_id=case_id_of(case),
                    message=case.message,
                    reruns={},
                )
            rows = await self.repo.failures(run.id)
        if execution is not None and execution.summary.passed == 0 and rows:
            verdicts = [
                from_message(
                    f.message, by_node[f.node_id].details if f.node_id in by_node else None
                )
                for f in rows
            ]
            if all(v is not None and v.kind == "environment" for v in verdicts):
                # Nothing reached the app: reruns, analysis and repairs would only
                # repeat the same timeout, for an hour. Say so and stop.
                raise TargetUnreachableError(
                    f"No test could reach the application at {self._target(run).url} "
                    f"({rows[0].message or 'no answer'}). Check the project's base URL "
                    "and that the application is running."
                )
        # The benchmark scores each run on its own: nothing carried from earlier ones.
        remembers = not run.config.get("benchmark")
        quarantine = await memory.quarantined(self.repo, run) if remembers else set()
        for failure in rows:
            if failure.status == "open" and memory.test_key(failure.node_id) in quarantine:
                # Known flaky: no reruns and no model, and it does not count as a failure.
                await self.repo.update_failure(
                    failure.id,
                    verdict="flaky",
                    confidence=1.0,
                    summary=f"quarantined: judged flaky in at least {memory.QUARANTINE_AFTER} "
                    f"of the last {memory.WINDOW} runs",
                    decided_by="quarantine",
                    status="confirmed",
                )
        rows = await self.repo.failures(run.id)
        await self._rerun(run, [f for f in rows if f.status == "open" and not f.reruns], by_node)
        rows = await self.repo.failures(run.id)

        budget = self._budget(run)
        modules: dict[str, list[tuple[Failure, CaseResult | None, RuleVerdict | None]]] = {}
        for failure in rows:
            if failure.status != "open":
                continue
            found = by_node.get(failure.node_id)
            outcomes = [Outcome(o) for o in failure.reruns.get("outcomes", [])]
            rule = from_reruns(outcomes) or from_message(
                failure.message, found.details if found else None
            )
            broken = self._broken(run, found) if rule is None else None
            if rule is not None:
                await self.repo.update_failure(
                    failure.id,
                    verdict=rule.kind,
                    confidence=rule.confidence,
                    summary=rule.summary,
                    decided_by="rules",
                    status="confirmed",
                )
                continue
            module = found.pytest_node.split("::")[0] if found else failure.node_id
            modules.setdefault(module, []).append((failure, found, broken))

        # Most of the time goes to models and to starting sandboxes, so test files are
        # handled side by side. Failures of one file take turns (a repair rewrites the
        # file), and so do executions: they share one application and its data.
        semaphore = asyncio.Semaphore(run.config.get("parallel_authors", 3))
        app_lock = asyncio.Lock()

        async def one(work: list[tuple[Failure, CaseResult | None, RuleVerdict | None]]) -> None:
            async with semaphore:
                for failure, found, broken in work:
                    latest = await self._analyse_and_repair(
                        run, failure, found, budget, app_lock, broken
                    )
                    if latest is not None:  # the evidence of the repaired test
                        by_node[failure.node_id] = latest

        async with asyncio.TaskGroup() as group:
            for work in modules.values():
                group.create_task(one(work))

        for failure in await self.repo.failures(run.id):
            if failure.verdict == "product_bug" and failure.status == "confirmed":
                found = by_node.get(failure.node_id)
                doubt = evidence.replay_mismatch(found.last_exchange if found else None)
                if doubt is not None:
                    # A bug that does not reproduce on its own is not reported as one.
                    await self.repo.update_failure(
                        failure.id, status="needs_human", summary=f"{failure.summary} ({doubt})"
                    )
                    continue
                sig = memory.signature(found, failure.message)
                criterion = self._criterion_of(run, found)
                known = (
                    await memory.known_report(self.repo, run, criterion, sig) if remembers else None
                )
                if known is not None and known.status == "rejected":
                    # A person said this is not a bug: do not ask them every night.
                    await self.repo.update_failure(
                        failure.id,
                        status="dismissed",
                        verdict="test_bug",
                        decided_by="earlier rejection",
                        summary=f"a reviewer rejected the same report (#{known.id}) "
                        f"in run {known.run_id}",
                    )
                    await self.repo.record(
                        run.id, "rejected_before", failure=failure.node_id, report=known.id
                    )
                    continue
                if known is not None:
                    # Reported by an earlier run: link to it, do not report it again.
                    await self.repo.update_failure(
                        failure.id,
                        status="known",
                        summary=f"{failure.summary} (already reported: #{known.id} "
                        f'"{known.title}" in run {known.run_id}, {known.status})',
                    )
                    await self.repo.record(
                        run.id, "known_bug", failure=failure.node_id, report=known.id
                    )
                    continue
                await self._report_bug(run, failure, found, budget, signature=sig)
        await self.repo.transition(run.id, RunState.REPORTING)

    async def _rerun(self, run: Run, need: list[Failure], by_node: dict[str, CaseResult]) -> None:
        """Rerun every new failure RERUNS times, all in one sandbox batch per round."""
        # A node id the sandbox refuses to select is triaged without reruns rather
        # than failing the whole run.
        nodes = {
            f.node_id: by_node[f.node_id].pytest_node
            for f in need
            if f.node_id in by_node and is_safe_node(by_node[f.node_id].pytest_node)
        }
        if not nodes:
            return
        suite = await self._materialize_suite(run)
        outcomes: dict[str, list[str]] = {node: [] for node in nodes}
        for round_ in range(1, RERUNS + 1):
            result = await self._run_suite(
                run, suite, sorted(set(nodes.values())), label=f"rerun-{round_}"
            )
            seen = {c.node_id: c.outcome for c in result.cases}
            for node in nodes:
                outcomes[node].append(str(seen.get(node, Outcome.ERROR)))
        for failure in need:
            if failure.node_id in outcomes:
                await self.repo.update_failure(
                    failure.id, reruns={"outcomes": outcomes[failure.node_id]}
                )

    async def _context(
        self, run: Run, failure: Failure, case: CaseResult | None, message: str, details: str
    ) -> FailureContext:
        inputs = self._inputs(run)
        plan = TestPlan.model_validate(run.plan) if run.plan else None
        planned = next((c for c in plan.cases if c.id == failure.case_id), None) if plan else None
        criterion = inputs.stories.criteria.get(planned.criterion_id) if planned else None
        module = case.pytest_node.split("::")[0] if case else ""
        files = await self.repo.test_files(run.id)
        outcomes = failure.reruns.get("outcomes", [])
        return FailureContext(
            run_id=run.id,
            node_id=failure.node_id,
            case=planned.model_dump() if planned else None,
            criterion=f"{criterion.id}: {criterion.text}" if criterion else "",
            story=inputs.stories.story_text(planned.story_id) if planned else "",
            test_source=files.get(module, ""),
            message=message,
            details=details,
            reruns=", ".join(outcomes) if outcomes else "",
            requests=evidence.transcript(case),
            attachments=self._attachments(run, case),
        )

    def _attachments(self, run: Run, case: CaseResult | None) -> list[str]:
        if case is None:
            return []
        slug = case.name.split("[")[0].replace("_", "-").lower()
        root = self.run_dir(run) / "artifacts"
        found = [
            p
            for p in root.rglob("*")
            if p.suffix in {".png", ".zip"} and slug in p.parent.name.lower()
        ]
        return sorted(str(p.relative_to(self.run_dir(run))) for p in found)[:6]

    async def _analyse_and_repair(
        self,
        run: Run,
        failure: Failure,
        case: CaseResult | None,
        budget: Budget,
        app_lock: asyncio.Lock,
        broken: RuleVerdict | None = None,
    ) -> CaseResult | None:
        """The model's verdict, and repairs while the test is the problem. ``broken``:
        code already knows it is (contract.py), so the model is not asked. Returns the
        last result of the test."""
        client = self.llm_factory(budget, run.config)
        message, details = failure.message or "", (case.details if case else "") or ""
        attempts = failure.repair_attempts
        max_repairs = run.config.get("max_repairs", 3)
        while True:
            context = await self._context(run, failure, case, message, details)
            if broken is not None:
                verdict = Verdict(kind="test_bug", confidence=1.0, summary=broken.summary)
            else:
                try:
                    async with mcp_tools(self.servers.specs(run=run), allow=TRIAGE_TOOLS) as tools:
                        analysed = await analyse(
                            client=client, budget=budget, context=context, tools=tools
                        )
                        verdict = analysed.output
                except AgentError as exc:
                    await self.repo.update_failure(
                        failure.id,
                        status="needs_human",
                        summary=f"triage failed: {exc}"[:2000],
                        decided_by="analyst",
                    )
                    return case
                await self._note_injections(run, "triage", analysed.injections)
            fields = {
                "verdict": verdict.kind,
                "confidence": verdict.confidence,
                "summary": verdict.summary,
                "decided_by": "rules" if broken is not None else "analyst",
            }
            if verdict.confidence < HUMAN_THRESHOLD:
                await self.repo.update_failure(failure.id, status="needs_human", **fields)
                return case
            if verdict.kind == "product_bug" or attempts >= max_repairs or case is None:
                await self.repo.update_failure(failure.id, status="confirmed", **fields)
                return case
            attempts += 1
            await self.repo.update_failure(failure.id, repair_attempts=attempts, **fields)
            outcome = await self._repair(
                run, failure, case, verdict, context, client, budget, app_lock
            )
            if outcome is not None and outcome.outcome is Outcome.PASSED:
                await self.repo.update_failure(
                    failure.id,
                    status="repaired",
                    summary=f"{verdict.summary} (repaired in {attempts} attempt(s))",
                )
                return outcome
            if outcome is not None:
                case, message, details = outcome, outcome.message or "", outcome.details or ""
                broken = self._broken(run, outcome)

    async def _repair(
        self,
        run: Run,
        failure: Failure,
        case: CaseResult,
        verdict: Verdict,
        context: FailureContext,
        client: LLMClient,
        budget: Budget,
        app_lock: asyncio.Lock,
    ) -> CaseResult | None:
        module = case.pytest_node.split("::")[0]
        folder, _, filename = module.rpartition("/")
        # One workspace per file: several files are repaired at the same time.
        place = f"{folder or 'root'}-{Path(filename).stem}".replace("/", "-")
        workspace = self.run_dir(run) / "repair" / place
        shutil.rmtree(workspace, ignore_errors=True)
        workspace.mkdir(parents=True)
        (workspace / filename).write_text(context.test_source, encoding="utf-8")
        runner = self.servers.runner(
            run=run,
            mode="author",
            workspace=workspace,
            artifacts=self.run_dir(run) / "artifacts" / f"repair-{place}",
            target=self._target(run),
        )
        analysis = f"{verdict.summary}\nExpected: {verdict.expected}\nObserved: {verdict.observed}"
        try:
            async with (
                mcp_tools(runner, allow={"write_test", "check_tests"}) as runner_tools,
                mcp_tools(self.servers.specs(run=run), allow=TRIAGE_TOOLS) as spec_tools,
            ):
                await repair_test(
                    client=client,
                    budget=budget,
                    module_path=filename,
                    module_source=context.test_source,
                    failure=f"{context.message}\n{context.details}",
                    analysis=analysis,
                    criterion=context.criterion,
                    requests=context.requests,
                    tools=[*runner_tools, *spec_tools],
                )
        except AgentError:
            return None
        repaired = (workspace / filename).read_text(encoding="utf-8")
        await self.repo.replace_test_file(run.id, module, repaired)
        if not is_safe_node(case.pytest_node):
            return None
        async with app_lock:
            suite = await self._materialize_suite(run)
            result = await self._run_suite(run, suite, [case.pytest_node], label="repair-check")
        return next((c for c in result.cases if c.node_id == failure.node_id), None)

    def _criterion_of(self, run: Run, case: CaseResult | None) -> str | None:
        if case is None or not run.plan:
            return None
        case_id = case_id_of(case)
        planned = next(
            (c for c in TestPlan.model_validate(run.plan).cases if c.id == case_id), None
        )
        return planned.criterion_id if planned else None

    async def _report_bug(
        self,
        run: Run,
        failure: Failure,
        case: CaseResult | None,
        budget: Budget,
        *,
        signature: str | None = None,
    ) -> None:
        reports = await self.repo.bug_reports(run.id)
        if any(b.failure_id == failure.id for b in reports) or any(
            failure.node_id in b.body for b in reports
        ):
            return  # already drafted (resumed run) or merged into another report
        context = await self._context(
            run, failure, case, failure.message or "", (case.details if case else "") or ""
        )
        verdict = Verdict(
            kind="product_bug", confidence=failure.confidence or 1.0, summary=failure.summary or ""
        )
        existing = {b.id: f"{b.title} ({b.criterion_id})" for b in reports}
        try:
            draft = (
                await draft_report(
                    client=self.llm_factory(budget, run.config),
                    budget=budget,
                    context=context,
                    verdict=verdict,
                    existing=existing,
                )
            ).output
        except AgentError as exc:
            await self.repo.record(run.id, "report_failed", failure=failure.node_id, error=str(exc))
            return
        duplicate = next((b for b in reports if b.id == draft.duplicate_of), None)
        if duplicate is not None:
            # Same problem found by another test: add the evidence to the existing report.
            extra = (
                f"\n\n## Also seen in\n- `{failure.node_id}`: "
                f"`{' '.join((failure.message or '').split())[:200]}`"
            )
            await self.repo.update_bug_report(duplicate.id, body=duplicate.body + extra)
            await self.repo.record(
                run.id, "duplicate_merged", failure=failure.node_id, into=duplicate.id
            )
            return
        criterion_id = (context.case or {}).get("criterion_id")
        proof = evidence.section(case, list(failure.reruns.get("outcomes", [])))
        await self.repo.add_bug_report(
            run.id,
            failure_id=failure.id,
            title=draft.title,
            severity=draft.severity,
            story_id=(context.case or {}).get("story_id"),
            criterion_id=criterion_id,
            body=render_bug_body(
                draft, verdict, context, str(criterion_id) if criterion_id else None
            ).rstrip()
            + "\n"
            + proof,
            attachments={"files": context.attachments, "signature": signature},
        )

    async def _report(self, run: Run) -> None:
        inputs = self._inputs(run)
        work = await self.repo.story_status(run.id)
        files = await self.repo.test_files(run.id)
        data = ReportData(
            run_id=run.id,
            target=run.target,
            model=run.config.get("model", "?"),
            state=RunState.COMPLETED,
            cost_usd=run.cost_usd,
            cost_by_agent=dict(run.cost_by_agent or {}),
            llm_calls=run.llm_calls,
            started_at=run.started_at,
            finished_at=utcnow(),
            plan=TestPlan.model_validate(run.plan) if run.plan else None,
            files=sorted(files),
            author_failures={s: w.error or "" for s, w in work.items() if w.status == "failed"},
            execution=SandboxResult.model_validate(run.execution) if run.execution else None,
        )
        data.failures = await self.repo.failures(run.id)
        data.bug_reports = await self.repo.bug_reports(run.id)
        needs_approval = not run.config.get("benchmark") and (
            bool(data.bug_reports)
            or any(f.status == "needs_human" for f in data.failures)
            or (run.config.get("publish_tests", True) and bool(files))
        )
        data.state = RunState.AWAITING_APPROVAL if needs_approval else RunState.COMPLETED
        report = render(data, inputs.stories)
        await self.repo.update_run(run.id, report=report)
        run_dir = self.run_dir(run)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "report.md").write_text(report, encoding="utf-8")
        await self.repo.transition(run.id, data.state, bug_reports=len(data.bug_reports))

    # -- publishing ---------------------------------------------------------------

    async def _publish(self, run: Run) -> None:
        """File what a human approved, through tracker-mcp, with the signed tokens."""
        approved = {
            (a.kind, a.item_id): a
            for a in await self.repo.approvals(run.id)
            if a.decision == "approve" and a.token
        }
        tracker = self.servers.tracker(
            run=run,
            target=self._target(run),
            output=self.run_dir(run) / "published",
            token=await self._tracker_token(run),
        )
        published = 0
        for bug in await self.repo.bug_reports(run.id):
            if bug.status == "filed":
                published += 1
                continue
            approval = approved.get(("issue", str(bug.id)))
            if bug.status != "approved" or approval is None:
                continue
            try:
                url = await call_tool(
                    tracker,
                    "draft_issue",
                    {
                        "item_id": str(bug.id),
                        "title": bug.title,
                        "body": bug.body,
                        "approval_token": approval.token,
                    },
                )
            except (MCPError, ToolCallError, OSError, ExceptionGroup) as exc:
                if _tampered(exc):
                    raise  # content changed after approval: stop, never file
                # The tracker could not be reached or said no (no egress, a revoked
                # token). The approval stands; the report says why it is not filed.
                reason = f"{exc}"[:300]
                await self.repo.update_bug_report(
                    bug.id, attachments={**bug.attachments, "publish_error": reason}
                )
                await self.repo.record(run.id, "publish_failed", bug=bug.id, error=reason)
                continue
            await self.repo.update_bug_report(bug.id, status="filed", issue_url=url)
            published += 1
        events = await self.repo.events(run.id)
        pr_done = any(e.kind == "test_pr_opened" for e in events)
        pr_approval = approved.get(("test_pr", "suite"))
        if pr_approval is not None and not pr_done:
            files = await self.repo.test_files(run.id)
            try:
                url = await call_tool(
                    tracker,
                    "open_test_pr",
                    {
                        "item_id": "suite",
                        "title": f"test: Proofline suite for {run.target} ({run.id})",
                        "body": _pr_body(run, files),
                        "files": files,
                        "approval_token": pr_approval.token,
                    },
                )
            except (MCPError, ToolCallError, OSError, ExceptionGroup) as exc:
                if _tampered(exc):
                    raise
                await self.repo.record(run.id, "publish_failed", item="suite", error=f"{exc}"[:300])
            else:
                await self.repo.record(run.id, "test_pr_opened", url=url)
                pr_done = True
        if pr_done:
            published += 1
        await self.repo.transition(
            run.id, RunState.PUBLISHED if published else RunState.CLOSED, published=published
        )


def _tampered(exc: BaseException) -> bool:
    """tracker-mcp refused the signed approval: an integrity failure, not an outage."""
    return "refused:" in str(exc)


def _pr_body(run: Run, files: dict[str, str]) -> str:
    listed = "\n".join(f"- `{path}`" for path in sorted(files))
    return (
        f"Generated by Proofline run `{run.id}` and approved by a human.\n\n"
        f"Each test is named after its test case and checks one acceptance criterion.\n\n"
        f"{listed}\n"
    )


def _case_map(authored: AuthoredTests, folder: str) -> dict[str, list[str]]:
    return {f"{folder}/{f.path}": f.case_ids for f in authored.files}
