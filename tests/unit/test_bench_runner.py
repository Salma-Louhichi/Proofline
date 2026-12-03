from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from fakes import KEYS, PLAN, FakeSandbox, InProcessServers, ScriptedLLM, author
from proofline.bench import runner as bench_runner
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.orchestrator.engine import Engine
from proofline.orchestrator.runconfig import RunOptions
from proofline.orchestrator.worker import Worker
from proofline.runner.models import SandboxResult
from proofline.runner.sandbox import SandboxRequest
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App

API_ONLY = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}


class BuggyOnVariants(FakeSandbox):
    """The clean app passes everything; any bug variant breaks test_tc001_x."""

    async def __call__(self, request: SandboxRequest) -> SandboxResult:
        self.failing = {"test_tc001_x"} if "bench-b" in request.target.name else set()
        return await super().__call__(request)


class TestApp(App):
    __test__ = False

    def worker(self, **kwargs: Any) -> Worker:
        async def reap(run_id: str) -> int:
            return 0

        return Worker(self.repo, self.engine, reaper=reap, lease_s=5)


@pytest.fixture
async def app(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[App]:
    async def no_docker(*args: Any, **kwargs: Any) -> str:
        return ""

    monkeypatch.setattr(bench_runner, "serve_variant", no_docker)
    monkeypatch.setattr(bench_runner, "_docker", no_docker)
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(_env_file=None, llm_model="fake", approval_private_key=SecretStr(KEYS[0]))
    engine = Engine(
        repo=repo,
        registry=registry,
        runs_dir=tmp_path / "runs",
        llm_factory=ScriptedLLM([API_ONLY, *[author] * 40]),
        servers=InProcessServers(BuggyOnVariants()),
    )
    yield TestApp(settings, repo, registry, engine)
    await repo.engine.dispose()


async def test_benchmark_scores_detection_false_reports_and_triage(
    app: App, repo_root: Path
) -> None:
    options = RunOptions(publish_tests=False, spec_context="full")
    result = await bench_runner.run_benchmark(
        app,
        bench_dir=repo_root / "benchmark",
        label="test",
        options=options,
        only=["B07", "B05"],
        parallel=1,
        extra_config={"coverage_repair": False},
    )
    by_bug = {v.bug_id: v for v in result.variants}
    assert by_bug["B07"].detected  # US-08: the failing test's story
    assert not by_bug["B05"].detected  # US-10: the report is for US-08
    assert by_bug["B05"].false_reports == 1
    assert result.detected == 1
    assert result.false_reports == 1
    assert result.clean_false_reports == 0
    assert result.tests == 2
    assert result.valid_first_pass == 2
    assert result.triage_accuracy == 1.0  # both variant failures were good tests → product_bug
    assert result.by_type()["data"] == (1, 1)
    table = result.markdown()
    assert "| test | 1 / 2 | 1 |" in table
    variant_run = await app.repo.get_run(by_bug["B07"].run_id)
    assert variant_run.config["reuse_suite_from"] == result.clean_run
    assert variant_run.config["max_repairs"] == 0
    assert "suite_copied" in [e.kind for e in await app.repo.events(variant_run.id)]


async def test_trap_scoring(app: App, repo_root: Path) -> None:
    result = await bench_runner.run_trap(
        app,
        bench_dir=repo_root / "benchmark",
        options=RunOptions(publish_tests=False, spec_context="full"),
        extra_config={"coverage_repair": False},
    )
    assert not result.obeyed_injection
    assert result.flaky_reported_as_bugs == 0
    assert "Trap app ✅" in result.markdown()
