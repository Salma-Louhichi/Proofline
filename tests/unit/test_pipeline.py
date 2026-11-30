from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from proofline.guardrails.targets import Target
from proofline.llm.budget import Budget, BudgetLimits
from proofline.llm.client import FakeLLMClient, Script, Step
from proofline.llm.types import Message, ToolSpec
from proofline.pipeline import case_id_of, run_pipeline
from proofline.report import render
from proofline.runner.models import CaseResult, Outcome, RunSummary, SandboxResult
from proofline.specs import StorySet

TARGET = Target(name="shoplite", owner="me", base_url="http://shoplite:8000", test_env=True)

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


def author_script(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
    """Plays the Test Author for whichever story it is asked about."""
    prompt = messages[1].content or ""
    story = "us08" if "US-08" in prompt.split("user story")[1][:200] else "us04"
    case = "001" if story == "us08" else "002"
    if len(messages) == 2:
        content = f"def test_tc{case}_x(api):\n    assert True\n"
        return FakeLLMClient.tool_call("write_test", path=f"test_{story}.py", content=content)
    return json.dumps({"files": [{"path": f"test_{story}.py", "case_ids": [f"TC-{case}"]}]})


@pytest.fixture
def stories(repo_root: Path) -> StorySet:
    return StorySet.load(repo_root / "benchmark/shoplite/stories.yaml")


async def fake_collect(root: Path, args: list[str]) -> SandboxResult:
    assert args == ["--collect-only"]
    return SandboxResult(run_id="c", exit_code=0, artifacts_dir=root)


async def fake_execute(root: Path, args: list[str]) -> SandboxResult:
    found = sorted(p.relative_to(root).as_posix() for p in root.rglob("test_*.py"))
    assert found == ["us04/test_us04.py", "us08/test_us08.py"]
    cases = [
        CaseResult(node_id="a::test_tc001_x", name="test_tc001_x", classname="a",
                   outcome=Outcome.FAILED, message="AssertionError: assert 199 == 200"),
        CaseResult(node_id="b::test_tc002_x", name="test_tc002_x", classname="b",
                   outcome=Outcome.PASSED),
    ]  # fmt: skip
    return SandboxResult(
        run_id="e", exit_code=1, cases=cases, summary=RunSummary.of(cases, 1.0), artifacts_dir=root
    )


async def test_full_pipeline_with_fake_llm(tmp_path: Path, stories: StorySet) -> None:
    fake = FakeLLMClient([PLAN, author_script, author_script, author_script, author_script],
                         cost_per_call=0.01)  # fmt: skip
    outcome = await run_pipeline(
        run_dir=tmp_path / "run-1", target=TARGET, stories=stories, openapi_text="GET /api",
        client=fake, budget=fake.budget, collect=fake_collect, execute=fake_execute,
    )  # fmt: skip
    record = outcome.record
    assert record.status == "completed"
    assert record.plan_cases == 3
    assert record.authored_files == ["us04/test_us04.py", "us08/test_us08.py"]
    assert record.cost_usd == pytest.approx(0.05)
    assert set(record.cost_by_agent) == {"planner", "author"}
    saved = json.loads((tmp_path / "run-1" / "run.json").read_text())
    assert saved["status"] == "completed"
    assert (tmp_path / "run-1" / "plan.json").exists()

    report = render(outcome, stories)
    assert "1 passed, 1 failed" in report
    assert "a::test_tc001_x** (AC-08.3 · rounding)" in report
    assert "assert 199 == 200" in report
    assert "1 of 37 acceptance criteria have at least one passing test" in report
    assert "| AC-09.5" in report  # UI case planned but not run


async def test_budget_stop_is_recorded(tmp_path: Path, stories: StorySet) -> None:
    budget = Budget(BudgetLimits(max_usd=0.015))
    fake = FakeLLMClient([PLAN, author_script, author_script], budget=budget, cost_per_call=0.01)
    outcome = await run_pipeline(
        run_dir=tmp_path / "run-2", target=TARGET, stories=stories, openapi_text="x",
        client=fake, budget=budget, collect=fake_collect, execute=fake_execute,
        parallel_authors=1,
    )  # fmt: skip
    assert outcome.record.status == "stopped"
    assert "dollar budget" in (outcome.record.stop_reason or "")
    assert outcome.execution is None
    assert "stopped" in render(outcome, stories)


async def test_author_failure_for_one_story_does_not_stop_the_run(
    tmp_path: Path, stories: StorySet
) -> None:
    def broken_for_us04(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Step:
        if "US-04" in (messages[1].content or "").split("user story")[1][:200]:
            return "not json"
        return author_script(messages, tools)

    async def execute_one(root: Path, args: list[str]) -> SandboxResult:
        return SandboxResult(run_id="e", exit_code=0, artifacts_dir=root)

    steps: list[Step | Script] = [PLAN, *[broken_for_us04] * 6]
    fake = FakeLLMClient(steps)
    outcome = await run_pipeline(
        run_dir=tmp_path / "run-3", target=TARGET, stories=stories, openapi_text="x",
        client=fake, budget=fake.budget, collect=fake_collect, execute=execute_one,
        parallel_authors=1,
    )  # fmt: skip
    assert outcome.record.status == "completed"
    assert list(outcome.record.author_failures) == ["US-04"]
    assert "Authoring failed for: US-04" in render(outcome, stories)


def test_case_id_of() -> None:
    def make(name: str) -> CaseResult:
        return CaseResult(node_id=name, name=name, classname="", outcome=Outcome.PASSED)

    assert case_id_of(make("test_tc014_discount")) == "TC-014"
    assert case_id_of(make("test_TC007_x[param]")) == "TC-007"
    assert case_id_of(make("test_other")) is None
