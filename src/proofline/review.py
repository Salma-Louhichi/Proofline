"""Human review: the decisions behind gate 1 (plan) and gate 2 (bug reports, test PR).

Shared by the REST API, the review pages and the CLI. Every approval is signed
(see approvals.py) over the exact content approved, so what gets published is
exactly what a human saw. When nothing is left to decide, the run moves on to
PUBLISHING and a worker files the approved items.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, ValidationError

from proofline.agents.planner import TestPlan
from proofline.approvals import ApprovalClaims, content_hash, issue_content, pr_content, sign
from proofline.orchestrator.states import RunState

if TYPE_CHECKING:
    from proofline.config import Settings
    from proofline.storage.models import BugReport, Failure, Run
    from proofline.storage.repo import Repository

Decision = Literal["approve", "reject"]
HumanVerdict = Literal["product_bug", "test_bug", "flaky", "environment"]


class ReviewError(ValueError):
    """The decision is not possible in the run's current state."""


class ReviewState(BaseModel):
    run_id: str
    state: str
    plan_pending: bool
    bugs: list[dict[str, Any]]
    needs_human: list[dict[str, Any]]
    test_pr: dict[str, Any] | None
    complete: bool
    known: list[dict[str, Any]] = Field(
        default_factory=list
    )  # reported by an earlier run, still failing


def _sign(
    settings: Settings,
    run: Run,
    kind: Any,
    item_id: str,
    content: str,
    approver: str,
    approver_id: str | None,
) -> tuple[str, str]:
    if settings.approval_private_key is None:
        raise ReviewError("approval signing key is not configured (proofline keys generate)")
    digest = content_hash(content)
    claims = ApprovalClaims(
        run_id=run.id,
        kind=kind,
        item_id=item_id,
        content_sha256=digest,
        approver=approver,
        approved_at=datetime.now(UTC),
        approver_id=approver_id,
        org_id=run.org_id,
    )
    return sign(settings.approval_private_key.get_secret_value(), claims), digest


async def _test_pr_item(repo: Repository, run: Run) -> dict[str, Any] | None:
    if not run.config.get("publish_tests", True):
        return None
    files = await repo.test_files(run.id)
    if not files:
        return None
    decided = [a for a in await repo.approvals(run.id) if a.kind == "test_pr"]
    return {
        "item_id": "suite",
        "files": sorted(files),
        "content_sha256": content_hash(pr_content(files)),
        "decision": decided[-1].decision if decided else None,
    }


def _bug_dict(bug: BugReport) -> dict[str, Any]:
    return {
        "id": bug.id,
        "title": bug.title,
        "severity": bug.severity,
        "story_id": bug.story_id,
        "criterion_id": bug.criterion_id,
        "body": bug.body,
        "status": bug.status,
        "issue_url": bug.issue_url,
        "attachments": bug.attachments.get("files", []),
        "content_sha256": content_hash(issue_content(bug.title, bug.body)),
    }


def _failure_dict(f: Failure) -> dict[str, Any]:
    return {
        "id": f.id,
        "node_id": f.node_id,
        "verdict": f.verdict,
        "confidence": f.confidence,
        "summary": f.summary,
        "message": f.message,
        "reruns": f.reruns.get("outcomes", []),
    }


async def review_state(repo: Repository, run_id: str) -> ReviewState:
    run = await repo.get_run(run_id)
    bugs = await repo.bug_reports(run_id)
    failures = await repo.failures(run_id)
    pending_humans = [f for f in failures if f.status == "needs_human"]
    pr = await _test_pr_item(repo, run)
    complete = (
        not any(b.status == "draft" for b in bugs)
        and not pending_humans
        and (pr is None or pr["decision"] is not None)
    )
    return ReviewState(
        run_id=run_id,
        state=run.state,
        plan_pending=run.state == RunState.PLAN_REVIEW,
        bugs=[_bug_dict(b) for b in bugs],
        needs_human=[_failure_dict(f) for f in pending_humans],
        test_pr=pr,
        complete=complete,
        known=[_failure_dict(f) for f in failures if f.status == "known"],
    )


async def _require(repo: Repository, run_id: str, state: RunState) -> Run:
    run = await repo.get_run(run_id)
    if run.state != state:
        raise ReviewError(f"run is {run.state}, not {state}")
    return run


async def advance_if_done(repo: Repository, run_id: str) -> bool:
    """Move a fully reviewed run to PUBLISHING (a worker files the approved items)."""
    state = await review_state(repo, run_id)
    if state.state == RunState.AWAITING_APPROVAL and state.complete:
        await repo.transition(run_id, RunState.PUBLISHING)
        return True
    return False


async def decide_plan(
    repo: Repository,
    settings: Settings,
    run_id: str,
    decision: Decision,
    approver: str,
    plan: dict[str, Any] | None = None,
    reason: str | None = None,
    *,
    approver_id: str | None = None,
) -> None:
    run = await _require(repo, run_id, RunState.PLAN_REVIEW)
    if decision == "reject":
        await repo.add_approval(
            run_id,
            kind="plan",
            item_id="plan",
            decision="reject",
            approver=approver,
            user_id=approver_id,
            reason=reason,
        )
        await repo.transition(run_id, RunState.CANCELLED, reason=f"plan rejected: {reason or ''}")
        return
    if plan is not None:
        try:
            edited = TestPlan.model_validate(plan)
        except ValidationError as exc:
            raise ReviewError(f"edited plan is invalid: {exc}") from exc
        await repo.update_run(run_id, plan=edited.model_dump())
    final = plan if plan is not None else run.plan or {}
    token, digest = _sign(settings, run, "plan", "plan", str(final), approver, approver_id)
    await repo.add_approval(
        run_id,
        kind="plan",
        item_id="plan",
        decision="approve",
        approver=approver,
        user_id=approver_id,
        content_sha256=digest,
        token=token,
    )
    await repo.transition(run_id, RunState.EXPLORING, edited=plan is not None)


async def decide_bug(
    repo: Repository,
    settings: Settings,
    run_id: str,
    bug_id: int,
    decision: Decision,
    approver: str,
    *,
    title: str | None = None,
    body: str | None = None,
    reason: str | None = None,
    approver_id: str | None = None,
) -> bool:
    run = await _require(repo, run_id, RunState.AWAITING_APPROVAL)
    bug = await repo.get_bug_report(bug_id)
    if bug.run_id != run_id:
        raise ReviewError("bug report belongs to another run")
    if bug.status != "draft":
        raise ReviewError(f"bug report is already {bug.status}")
    if decision == "reject":
        await repo.update_bug_report(bug_id, status="rejected")
        await repo.add_approval(
            run_id,
            kind="issue",
            item_id=str(bug_id),
            decision="reject",
            approver=approver,
            user_id=approver_id,
            reason=reason,
        )
    else:
        final_title, final_body = title or bug.title, body or bug.body
        token, digest = _sign(
            settings,
            run,
            "issue",
            str(bug_id),
            issue_content(final_title, final_body),
            approver,
            approver_id,
        )
        await repo.update_bug_report(bug_id, status="approved", title=final_title, body=final_body)
        await repo.add_approval(
            run_id,
            kind="issue",
            item_id=str(bug_id),
            decision="approve",
            approver=approver,
            user_id=approver_id,
            content_sha256=digest,
            token=token,
        )
    return await advance_if_done(repo, run_id)


async def decide_test_pr(
    repo: Repository,
    settings: Settings,
    run_id: str,
    decision: Decision,
    approver: str,
    reason: str | None = None,
    *,
    approver_id: str | None = None,
) -> bool:
    run = await _require(repo, run_id, RunState.AWAITING_APPROVAL)
    item = await _test_pr_item(repo, run)
    if item is None:
        raise ReviewError("this run has no test pull request to review")
    if item["decision"] is not None:
        raise ReviewError(f"test pull request is already {item['decision']}d")
    token = digest = None
    if decision == "approve":
        files = await repo.test_files(run_id)
        token, digest = _sign(
            settings, run, "test_pr", "suite", pr_content(files), approver, approver_id
        )
    await repo.add_approval(
        run_id,
        kind="test_pr",
        item_id="suite",
        decision=decision,
        approver=approver,
        user_id=approver_id,
        reason=reason,
        content_sha256=digest,
        token=token,
    )
    return await advance_if_done(repo, run_id)


async def resolve_failure(
    repo: Repository,
    run_id: str,
    failure_id: int,
    verdict: HumanVerdict,
    approver: str,
) -> bool:
    """The human queue: a person decides what the analyst was unsure about."""
    await _require(repo, run_id, RunState.AWAITING_APPROVAL)
    failures = {f.id: f for f in await repo.failures(run_id)}
    failure = failures.get(failure_id)
    if failure is None or failure.status != "needs_human":
        raise ReviewError("no such failure waiting for a human")
    await repo.update_failure(
        failure_id,
        verdict=verdict,
        status="confirmed",
        decided_by=f"human:{approver}",
        confidence=1.0,
    )
    if verdict == "product_bug":
        body = (
            f"**Failing test:** `{failure.node_id}`\n\n## Observed\n`{failure.message or ''}`\n\n"
            f"## Triage\n{failure.summary or 'Confirmed as a product bug by a reviewer.'}\n\n"
            f"_Classified by {approver}; edit before approving._"
        )
        await repo.add_bug_report(
            run_id,
            failure_id=failure_id,
            severity="major",
            title=f"Failure in {failure.node_id.split('::')[-1]}"[:120],
            body=body,
        )
    return await advance_if_done(repo, run_id)
