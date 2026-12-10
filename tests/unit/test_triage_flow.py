"""Triage, repair, the human gates and publishing, end to end with fakes."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

import fakes
from fakes import KEYS, PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.client import FakeLLMClient, Step
from proofline.llm.types import Message, ToolSpec
from proofline.orchestrator.states import RunState
from proofline.review import (
    ReviewError,
    decide_bug,
    decide_plan,
    decide_test_pr,
    resolve_failure,
    review_state,
)
from proofline.runner.models import SandboxResult
from proofline.runner.sandbox import SandboxRequest
from proofline.storage.repo import Repository, make_engine

API_ONLY = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


@pytest.fixture
def registry(repo_root: Path) -> TargetRegistry:
    return TargetRegistry.load(repo_root / "targets.yaml")


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, approval_private_key=SecretStr(KEYS[0]))


async def drive(
    repo: Repository,
    registry: TargetRegistry,
    tmp_path: Path,
    sandbox: FakeSandbox,
    steps: list[Any],
    **options: Any,
) -> tuple[str, Any]:
    run_id = await new_run(repo, registry, **options)
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM(steps), sandbox)
    return run_id, await engine.drive(run_id)


async def test_flaky_failure_is_decided_by_reruns_without_a_model(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    llm_steps = [API_ONLY, *[author] * 8]
    run_id, run = await drive(
        repo, registry, tmp_path, FakeSandbox(flaky={"test_tc001_x"}), llm_steps
    )
    assert run.state == RunState.COMPLETED
    [failure] = await repo.failures(run_id)
    assert failure.verdict == "flaky"
    assert failure.decided_by == "rules"
    assert failure.reruns == {"outcomes": ["passed", "passed", "passed"]}
    assert "triage" not in run.cost_by_agent
    assert await repo.bug_reports(run_id) == []


async def test_test_bug_is_repaired_and_rerun(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(fakes.VERDICT, "kind", "test_bug")
    run_id, run = await drive(
        repo, registry, tmp_path, FakeSandbox(failing={"test_tc001_x"}), [API_ONLY, *[author] * 20]
    )
    assert run.state == RunState.COMPLETED
    [failure] = await repo.failures(run_id)
    assert (failure.verdict, failure.status, failure.repair_attempts) == ("test_bug", "repaired", 1)
    assert (await repo.test_files(run_id))["us08/test_us08.py"].startswith("# repaired")
    assert await repo.bug_reports(run_id) == []
    assert "repair" in run.cost_by_agent


async def test_unrepairable_test_bug_stops_after_the_repair_budget(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(fakes.VERDICT, "kind", "test_bug")

    def repair_does_nothing(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        if fakes.agent_of(messages) == "repair":
            return '{"files": [{"path": "x.py", "case_ids": []}]}'
        return author(messages, tools)

    run_id, run = await drive(
        repo,
        registry,
        tmp_path,
        FakeSandbox(failing={"test_tc001_x"}),
        [API_ONLY, *[repair_does_nothing] * 30],
        max_repairs=2,
    )
    [failure] = await repo.failures(run_id)
    assert (failure.status, failure.repair_attempts) == ("confirmed", 2)
    assert run.cost_by_agent["triage"] == pytest.approx(0.03)  # analysed 3 times


async def test_unsure_verdicts_go_to_a_human_who_decides(
    repo: Repository,
    registry: TargetRegistry,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(fakes.VERDICT, "confidence", 0.4)
    run_id, run = await drive(
        repo, registry, tmp_path, FakeSandbox(failing={"test_tc001_x"}), [API_ONLY, *[author] * 20]
    )
    assert run.state == RunState.AWAITING_APPROVAL
    state = await review_state(repo, run_id)
    assert [f["node_id"] for f in state.needs_human] == ["us08.test_us08::test_tc001_x"]
    assert not state.complete
    await resolve_failure(repo, run_id, state.needs_human[0]["id"], "product_bug", "salma")
    [bug] = await repo.bug_reports(run_id)
    assert bug.status == "draft"
    advanced = await decide_bug(repo, settings, run_id, bug.id, "reject", "salma", reason="dup")
    assert advanced  # nothing left to decide
    final = await make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox()).drive(
        run_id
    )
    assert final.state == RunState.CLOSED


async def test_approved_items_are_published_exactly_as_approved(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, settings: Settings
) -> None:
    run_id, run = await drive(
        repo,
        registry,
        tmp_path,
        FakeSandbox(failing={"test_tc001_x"}),
        [API_ONLY, *[author] * 20],
        publish_tests=True,
    )
    assert run.state == RunState.AWAITING_APPROVAL
    [bug] = await repo.bug_reports(run_id)
    assert not await decide_bug(
        repo, settings, run_id, bug.id, "approve", "salma", title="Edited title"
    )
    assert await decide_test_pr(repo, settings, run_id, "approve", "salma")
    assert (await repo.get_run(run_id)).state == RunState.PUBLISHING
    with pytest.raises(ReviewError, match="not awaiting_approval"):
        await decide_test_pr(repo, settings, run_id, "approve", "salma")

    final = await make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox()).drive(
        run_id
    )
    assert final.state == RunState.PUBLISHED
    [filed] = await repo.bug_reports(run_id)
    assert filed.status == "filed"
    issue = Path(filed.issue_url.removeprefix("file://"))  # type: ignore[union-attr]
    assert issue.read_text().startswith("# Edited title")
    published = tmp_path / "runs" / run_id / "published" / "pull-request" / "files"
    assert (published / "us08" / "test_us08.py").exists()
    kinds = [e.kind for e in await repo.events(run_id)]
    assert kinds.count("approved") == 2
    assert "test_pr_opened" in kinds


async def test_content_changed_after_approval_is_refused(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, settings: Settings
) -> None:
    run_id, _ = await drive(
        repo, registry, tmp_path, FakeSandbox(failing={"test_tc001_x"}), [API_ONLY, *[author] * 20]
    )
    [bug] = await repo.bug_reports(run_id)
    await decide_bug(repo, settings, run_id, bug.id, "approve", "salma")
    await repo.update_bug_report(bug.id, body="something a human never saw")
    final = await make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox()).drive(
        run_id
    )
    assert final.state == RunState.FAILED
    assert "content changed after approval" in (final.stop_reason or "")
    assert not (tmp_path / "runs" / run_id / "published" / "issues").exists()


async def test_plan_gate_parks_until_a_human_approves(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, settings: Settings
) -> None:
    run_id, run = await drive(repo, registry, tmp_path, FakeSandbox(), [API_ONLY], plan_review=True)
    assert run.state == RunState.PLAN_REVIEW
    assert await repo.claim("w1", 30) is None  # parked runs are not claimed
    edited = {"cases": API_ONLY["cases"][:1]}
    await decide_plan(repo, settings, run_id, "approve", "salma", plan=edited)
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([*[author] * 4]), FakeSandbox())
    final = await engine.drive(run_id)
    assert final.state == RunState.COMPLETED
    assert len(final.plan["cases"]) == 1  # type: ignore[index]


async def test_rejected_plan_cancels_the_run(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, settings: Settings
) -> None:
    run_id, _ = await drive(repo, registry, tmp_path, FakeSandbox(), [API_ONLY], plan_review=True)
    await decide_plan(repo, settings, run_id, "reject", "salma", reason="too broad")
    run = await repo.get_run(run_id)
    assert run.state == RunState.CANCELLED
    assert "too broad" in (run.stop_reason or "")


async def test_review_errors(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, settings: Settings
) -> None:
    run_id, _ = await drive(
        repo, registry, tmp_path, FakeSandbox(failing={"test_tc001_x"}), [API_ONLY, *[author] * 20]
    )
    [bug] = await repo.bug_reports(run_id)
    with pytest.raises(ReviewError, match="not plan_review"):
        await decide_plan(repo, settings, run_id, "approve", "x")
    with pytest.raises(ReviewError, match="no test pull request"):
        await decide_test_pr(repo, settings, run_id, "approve", "x")
    with pytest.raises(ReviewError, match="no such failure"):
        await resolve_failure(repo, run_id, 999, "flaky", "x")
    unsigned = Settings(_env_file=None)
    with pytest.raises(ReviewError, match="signing key"):
        await decide_bug(repo, unsigned, run_id, bug.id, "approve", "x")
    await decide_bug(repo, settings, run_id, bug.id, "reject", "x")
    with pytest.raises(ReviewError):
        await decide_bug(repo, settings, run_id, bug.id, "approve", "x")


async def test_duplicate_failures_are_merged_into_one_report(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_cases = {"cases": [*API_ONLY["cases"], {**API_ONLY["cases"][0], "id": "TC-004"}]}
    drafts: list[dict[str, Any]] = []

    def reporter_dedupes(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        if fakes.agent_of(messages) == "reporter":
            already = "#1:" in (messages[1].content or "")
            draft = {**fakes.DRAFT, "duplicate_of": 1 if already else None}
            drafts.append(draft)
            return json.dumps(draft)
        return author(messages, tools)

    def two_tests(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        step = reporter_dedupes(messages, tools)
        if fakes.agent_of(messages) == "api" and fakes.story_of(messages) == "us08":
            done = sum(1 for m in messages if m.role == "tool")
            if done == 1:
                source = "def test_tc001_x(api):\n    pass\ndef test_tc004_y(api):\n    pass\n"
                return FakeLLMClient.tool_call("write_test", path="test_us08.py", content=source)
        return step

    run_id, _run = await drive(
        repo,
        registry,
        tmp_path,
        FakeSandbox(failing={"test_tc001_x", "test_tc004_y"}),
        [two_cases, *[two_tests] * 30],
    )
    reports = await repo.bug_reports(run_id)
    assert len(reports) == 1
    assert "## Also seen in" in reports[0].body
    assert "test_tc004_y" in reports[0].body
    assert [d["duplicate_of"] for d in drafts] == [None, 1]
    assert "duplicate_merged" in [e.kind for e in await repo.events(run_id)]


def _call(path: str, status: int, **more: Any) -> dict[str, Any]:
    return {"method": "POST", "url": f"http://shoplite:8000{path}", "path": path,
            "status": status, **more}  # fmt: skip


async def test_a_test_that_guessed_an_endpoint_never_becomes_a_bug_report(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    sandbox = FakeSandbox(
        failing={"test_tc001_x"}, http={"test_tc001_x": [_call("/api/token", 404)]}
    )
    run_id, run = await drive(repo, registry, tmp_path, sandbox, [API_ONLY, *[author] * 20])
    [failure] = await repo.failures(run_id)
    assert failure.verdict == "test_bug"
    assert failure.decided_by == "rules"
    assert "POST /api/token, which is not in the API description" in (failure.summary or "")
    assert await repo.bug_reports(run_id) == []
    assert "triage" not in run.cost_by_agent  # no model was asked


async def test_a_bug_that_does_not_reproduce_alone_goes_to_a_human(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    flaky = _call("/api/cart/items", 500, method="GET", replay_status=200)
    sandbox = FakeSandbox(failing={"test_tc001_x"}, http={"test_tc001_x": [flaky]})
    run_id, _ = await drive(repo, registry, tmp_path, sandbox, [API_ONLY, *[author] * 20])
    [failure] = await repo.failures(run_id)
    assert failure.status == "needs_human"
    assert "answered 200, not 500" in (failure.summary or "")
    assert await repo.bug_reports(run_id) == []


async def test_every_bug_report_ends_with_the_recorded_evidence(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    real = _call("/api/cart/items", 500, method="GET", replay_status=500,
                 response_body='{"detail": "boom"}')  # fmt: skip
    sandbox = FakeSandbox(failing={"test_tc001_x"}, http={"test_tc001_x": [real]})
    run_id, _ = await drive(repo, registry, tmp_path, sandbox, [API_ONLY, *[author] * 20])
    [bug] = await repo.bug_reports(run_id)
    assert "## Evidence (recorded by Proofline)" in bug.body
    assert "`GET http://shoplite:8000/api/cart/items`" in bug.body
    assert "Replayed once outside the test: 500 (same answer)" in bug.body
    assert '{"detail": "boom"}' in bug.body


async def test_files_are_triaged_side_by_side_but_the_application_is_used_by_one(
    repo: Repository, registry: TargetRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(fakes.VERDICT, "kind", "test_bug")
    busy = {"collect": 0, "run": 0}
    most = {"collect": 0, "run": 0}

    class Watched(FakeSandbox):
        async def __call__(self, request: SandboxRequest) -> SandboxResult:
            kind = "collect" if "--collect-only" in request.pytest_args else "run"
            if kind == "run" or "repair" in str(request.tests_dir):
                busy[kind] += 1
                most[kind] = max(most[kind], busy[kind])
                await asyncio.sleep(0.2)
                busy[kind] -= 1
            return await super().__call__(request)

    two_stories = {"cases": [c for c in fakes.PLAN["cases"] if c["type"] == "api"]}
    run_id, run = await drive(
        repo,
        registry,
        tmp_path,
        Watched(failing={"test_tc001_x", "test_tc002_x"}),
        [two_stories, *[author] * 40],
        parallel=3,
    )
    assert run.state == RunState.COMPLETED
    failures = await repo.failures(run_id)
    assert [f.status for f in failures] == ["repaired", "repaired"]
    files = await repo.test_files(run_id)
    assert all(source.startswith("# repaired") for source in files.values())
    assert most == {"collect": 2, "run": 1}
