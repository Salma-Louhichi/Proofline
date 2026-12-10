"""What earlier runs of the same project already know.

- Known bugs (QA 5): a product failure on the same acceptance criterion, with
  the same signature as a report from an earlier run, is linked to that report
  instead of producing a new one. Teams see a bug once, not once per run. If the
  criterion passed in a run since that report, the bug came back: it is a
  regression and is reported again. A report a person rejected is not drafted
  again either: they already decided.
- Flaky quarantine (QA 7): a test triage judged flaky in at least
  ``QUARANTINE_AFTER`` of the project's last ``WINDOW`` runs is quarantined. Its
  failures are counted as flaky at once, with no reruns and no model. Only
  flakiness measured by reruns counts, never an earlier quarantine, so a
  quarantine expires and the test is measured again: it cannot mute a test that
  has started to fail for good.

Generated test names change between runs (``test_tc014_discount_rounds``), so a
test is known by its criterion and the name without the case number.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

from sqlalchemy import select

from proofline import history
from proofline.storage.models import BugReport, Failure, Run

if TYPE_CHECKING:
    from proofline.runner.models import CaseResult
    from proofline.storage.repo import Repository

WINDOW = 5
QUARANTINE_AFTER = 2
_CASE_NUMBER = re.compile(r"test_tc\d{3}_?", re.IGNORECASE)
_VOLATILE = re.compile(r"0x[0-9a-f]+|[0-9a-f]{8,}|\d+", re.IGNORECASE)
_NUMERIC_SEGMENT = re.compile(r"/(?:\d+|[0-9a-f-]{8,})(?=/|$)", re.IGNORECASE)


def test_key(node_id: str) -> str:
    """``us08.test_us08::test_tc014_discount_rounds[chromium]`` → ``discount_rounds``."""
    name = node_id.rsplit("::", 1)[-1].split("[")[0]
    return _CASE_NUMBER.sub("", name).lower()


def signature(case: CaseResult | None, message: str | None) -> str:
    """The shape of a failure, without the values that change between runs."""
    exchange = case.last_exchange if case else None
    # A page that opened fine says nothing about what failed on it: the message does.
    told = exchange is not None and (exchange.kind == "api" or (exchange.status or 0) >= 400)
    if exchange is not None and told and exchange.status is not None:
        path = _NUMERIC_SEGMENT.sub("/{id}", exchange.path)
        return f"http {exchange.method.upper()} {path} {exchange.status}"
    text = " ".join((message or "").split())[:200].lower()
    return "msg " + _VOLATILE.sub("#", text)


def _same_scope(run: Run) -> object:
    if run.project_id:
        return Run.project_id == run.project_id
    return Run.project_id.is_(None) & (Run.target == run.target)


async def known_report(
    repo: Repository, run: Run, criterion_id: str | None, sig: str
) -> BugReport | None:
    """An earlier run's report of this failure, if there is one. Its status may be
    "rejected": the caller then drops the failure instead of calling it a known bug."""
    if not criterion_id:
        return None
    async with repo.session() as s:
        rows = await s.scalars(
            select(BugReport)
            .join(Run, Run.id == BugReport.run_id)
            .where(
                _same_scope(run),  # type: ignore[arg-type]
                Run.id != run.id,
                BugReport.criterion_id == criterion_id,
            )
            .order_by(BugReport.created_at.desc())
            .limit(50)
        )
        found = next((b for b in rows if (b.attachments or {}).get("signature") == sig), None)
    if found is None or await _passed_since(repo, run, found, criterion_id):
        return None
    return found


async def _passed_since(repo: Repository, run: Run, report: BugReport, criterion_id: str) -> bool:
    """Whether the criterion passed in a run between the report and this run."""
    async with repo.session() as s:
        reported = await s.get(Run, report.run_id)
        if reported is None:
            return False
        between = list(
            await s.scalars(
                select(Run)
                .where(
                    _same_scope(run),  # type: ignore[arg-type]
                    Run.created_at > reported.created_at,
                    Run.created_at < run.created_at,
                )
                .order_by(Run.created_at.desc())
                .limit(20)
            )
        )
    for earlier in between:
        result = await history.coverage(repo, earlier)
        if result and any(c.id == criterion_id and c.status == "passing" for c in result.criteria):
            return True
    return False


async def quarantined(repo: Repository, run: Run) -> set[str]:
    """Tests judged flaky in enough of the project's recent runs."""
    async with repo.session() as s:
        recent = list(
            await s.scalars(
                select(Run.id)
                .where(_same_scope(run), Run.id != run.id, Run.created_at < run.created_at)  # type: ignore[arg-type]
                .order_by(Run.created_at.desc())
                .limit(WINDOW)
            )
        )
        if not recent:
            return set()
        flaky = await s.execute(
            select(Failure.run_id, Failure.node_id).where(
                Failure.run_id.in_(recent),
                Failure.verdict == "flaky",
                Failure.decided_by != "quarantine",
            )
        )
        runs_per_test: Counter[str] = Counter()
        for key in {(run_id, test_key(node)) for run_id, node in flaky}:
            runs_per_test[key[1]] += 1
    return {key for key, count in runs_per_test.items() if count >= QUARANTINE_AFTER}
