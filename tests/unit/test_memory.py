"""What earlier runs know: known bugs are linked, not reported again (QA 5), and
tests flaky across runs are quarantined (QA 7)."""

from __future__ import annotations

from pathlib import Path

from fakes import (
    API_ONLY,
    FakeSandbox,
    ScriptedLLM,
    author,
    drive_new_run,
    make_engine_for,
    new_run,
)
from proofline.guardrails.targets import TargetRegistry
from proofline.runner.models import CaseResult, HttpExchange, Outcome
from proofline.storage.repo import Repository
from proofline.triage import memory


def test_a_test_is_known_by_its_name_without_the_case_number() -> None:
    assert memory.test_key("us08.test_us08::test_tc014_discount_rounds[chromium]") == (
        "discount_rounds"
    )
    assert memory.test_key("m::test_TC001_x") == "x"


def _case(path: str, status: int) -> CaseResult:
    exchange = HttpExchange(method="get", url=f"http://a{path}", path=path, status=status)
    return CaseResult(node_id="m::t", name="t", classname="m", outcome=Outcome.FAILED,
                      http=[exchange])  # fmt: skip


def test_a_signature_ignores_values_that_change_between_runs() -> None:
    assert memory.signature(_case("/api/orders/123", 500), None) == (
        "http GET /api/orders/{id} 500"
    )
    assert memory.signature(_case("/api/orders/9", 500), None) == memory.signature(
        _case("/api/orders/77", 500), None
    )
    first = memory.signature(None, "assert 199 == 200 for order 4f3a9c2e1b")
    assert first == memory.signature(None, "assert 245 == 300 for order 77aa00bb11")
    assert first != memory.signature(None, "KeyError: 'total'")


async def test_a_bug_seen_again_is_linked_not_reported_again(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    [report] = await repo.bug_reports(first)
    assert report.attachments["signature"].startswith("msg ")
    second = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    assert await repo.bug_reports(second) == []
    [failure] = await repo.failures(second)
    assert failure.status == "known"
    assert f"already reported: #{report.id}" in (failure.summary or "")
    assert "known_bug" in [e.kind for e in await repo.events(second)]
    assert (await repo.get_run(second)).state == "completed"  # nothing new to decide


async def test_a_rejected_report_does_not_hide_the_bug_next_time(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    [report] = await repo.bug_reports(first)
    await repo.update_bug_report(report.id, status="rejected")
    second = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    assert len(await repo.bug_reports(second)) == 1


async def test_a_test_flaky_in_two_runs_is_quarantined_on_the_third(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    for _ in range(memory.QUARANTINE_AFTER):
        flaky_run = await drive_new_run(repo, registry, tmp_path, flaky={"test_tc001_x"})
        [f] = await repo.failures(flaky_run)
        assert f.verdict == "flaky"
        assert f.decided_by == "rules"  # measured by reruns
    sandbox = FakeSandbox(failing={"test_tc001_x"})
    run_id = await new_run(repo, registry)
    engine = make_engine_for(repo, registry, tmp_path / "q",
                             ScriptedLLM([API_ONLY, *[author] * 20]), sandbox)  # fmt: skip
    run = await engine.drive(run_id)
    [failure] = await repo.failures(run_id)
    assert failure.verdict == "flaky"
    assert failure.decided_by == "quarantine"
    assert not [r for r in sandbox.requests if r.select]  # no reruns spent on it
    assert await repo.bug_reports(run_id) == []
    assert run.state == "completed"
