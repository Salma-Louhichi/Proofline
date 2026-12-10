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


async def test_a_rejected_report_is_not_drafted_again_every_night(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    first = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    [report] = await repo.bug_reports(first)
    await repo.update_bug_report(report.id, status="rejected")
    for _ in range(2):
        run_id = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
        assert await repo.bug_reports(run_id) == []
        [failure] = await repo.failures(run_id)
        assert (failure.status, failure.decided_by) == ("dismissed", "earlier rejection")
        assert f"#{report.id}" in (failure.summary or "")
    await drive_new_run(repo, registry, tmp_path)  # it passes now...
    back = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    assert len(await repo.bug_reports(back)) == 1  # ...and breaking again is news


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


async def test_a_bug_that_was_fixed_and_came_back_is_reported_again(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    await drive_new_run(repo, registry, tmp_path)  # fixed: the criterion passes
    back = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    assert len(await repo.bug_reports(back)) == 1  # a regression, not an old story
    after = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    assert await repo.bug_reports(after) == []  # and known from then on


async def test_a_quarantine_expires_instead_of_muting_a_test_for_good(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    for _ in range(memory.QUARANTINE_AFTER):
        await drive_new_run(repo, registry, tmp_path, flaky={"test_tc001_x"})
    reported = []
    for _ in range(memory.WINDOW):  # now it fails every time: a real bug
        run_id = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
        reported += await repo.bug_reports(run_id)
    assert len(reported) == 1


async def test_benchmark_runs_remember_nothing(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    run_id = await new_run(repo, registry)
    run = await repo.get_run(run_id)
    await repo.update_run(run_id, config={**run.config, "benchmark": True})
    llm = ScriptedLLM([API_ONLY, *[author] * 20])
    engine = make_engine_for(
        repo, registry, tmp_path / "b", llm, FakeSandbox(failing={"test_tc001_x"})
    )
    await engine.drive(run_id)
    assert len(await repo.bug_reports(run_id)) == 1  # scored on its own
    assert "suite_adapted" not in [e.kind for e in await repo.events(run_id)]


async def test_a_run_with_only_known_bugs_never_says_all_is_well(
    repo: Repository, registry: TargetRegistry, tmp_path: Path
) -> None:
    from proofline.notify import message_for
    from proofline.review import review_state
    from proofline.web.live import live_state

    await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    again = await drive_new_run(repo, registry, tmp_path, failing={"test_tc001_x"})
    run = await repo.get_run(again)
    assert run.state == "completed"
    assert len((await review_state(repo, again)).known) == 1  # what the CI check reads
    assert "still fail" in (await live_state(repo, run)).headline
    message = message_for(run, "Acme", "https://p", 0, known=1)
    assert message is not None
    assert "no product bug" not in message.title
    assert "1 reported bug(s) still failing" in message.title
