"""A project's dashboard: what the last runs found, cost and saved.

Every number comes from recorded runs. "Time saved" is an estimate, and the page
says with which assumptions: the minutes a person would spend writing a test,
checking one by hand, and investigating one failure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from proofline import history
from proofline.agents.planner import TestPlan
from proofline.runner.models import SandboxResult

if TYPE_CHECKING:
    from proofline.storage.models import Project, Run
    from proofline.storage.repo import Repository

MINUTES_TO_WRITE = 15  # one test case, by hand
MINUTES_TO_CHECK = 2  # running and checking one test by hand
MINUTES_TO_INVESTIGATE = 10  # one failure: reproduce, decide, write up
STATUSES = ("passing", "failing", "unclear", "untested")
W, H, PAD = 640, 180, 28  # chart viewBox and left padding for the axis labels


@dataclass
class Point:
    run_id: str
    when: datetime
    passed: int
    total: int
    criteria: dict[str, int]
    cost: float
    reports: int
    approved: int
    rejected: int
    written: int
    failures: int

    @property
    def pass_rate(self) -> float:
        return 100 * self.passed / self.total if self.total else 0.0

    @property
    def minutes_saved(self) -> int:
        return (
            self.written * MINUTES_TO_WRITE
            + self.total * MINUTES_TO_CHECK
            + self.failures * MINUTES_TO_INVESTIGATE
        )


@dataclass
class Mark:
    x: float
    y: float
    w: float
    h: float
    kind: str
    label: str


@dataclass
class Dashboard:
    points: list[Point]
    days: int
    stacked: list[Mark] = field(default_factory=list)
    line: str = ""
    dots: list[Mark] = field(default_factory=list)
    costs: list[Mark] = field(default_factory=list)
    cost_max: float = 0.0

    @property
    def latest(self) -> Point | None:
        return self.points[-1] if self.points else None

    @property
    def criteria_total(self) -> int:
        return sum(self.latest.criteria.values()) if self.latest else 0

    @property
    def cost(self) -> float:
        return sum(p.cost for p in self.points)

    @property
    def caught(self) -> int:
        return sum(p.approved for p in self.points)

    @property
    def precision(self) -> int | None:
        decided = sum(p.approved + p.rejected for p in self.points)
        return round(100 * self.caught / decided) if decided else None

    @property
    def hours_saved(self) -> float:
        return sum(p.minutes_saved for p in self.points) / 60

    @property
    def passing_change(self) -> int | None:
        if len(self.points) < 2:
            return None
        return self.points[-1].criteria["passing"] - self.points[-2].criteria["passing"]


async def _point(repo: Repository, run: Run) -> Point | None:
    if not run.execution or not run.plan:
        return None
    summary = SandboxResult.model_validate(run.execution).summary
    coverage = await history.coverage(repo, run)
    criteria = {s: coverage.count(s) if coverage else 0 for s in STATUSES}  # type: ignore[arg-type]
    bugs = await repo.bug_reports(run.id)
    adapted = [e for e in await repo.events(run.id) if e.kind == "suite_adapted"]
    cases = TestPlan.model_validate(run.plan).cases
    if adapted:
        planned = set(adapted[0].detail.get("planned", []))
        written = sum(1 for c in cases if c.story_id in planned)
    else:
        written = len(cases)
    return Point(
        run_id=run.id,
        when=run.created_at if run.created_at.tzinfo else run.created_at.replace(tzinfo=UTC),
        passed=summary.passed,
        total=summary.total,
        criteria=criteria,
        cost=run.cost_usd,
        reports=len(bugs),
        approved=sum(1 for b in bugs if b.status in ("approved", "filed")),
        rejected=sum(1 for b in bugs if b.status == "rejected"),
        written=written,
        failures=len(await repo.failures(run.id)),
    )


async def build(repo: Repository, project: Project, *, days: int = 30) -> Dashboard:
    since = datetime.now(UTC) - timedelta(days=days)
    runs = [r for r in await repo.list_runs(60, project_id=project.id)]
    points = []
    for run in sorted(runs, key=lambda r: r.created_at):
        created = run.created_at if run.created_at.tzinfo else run.created_at.replace(tzinfo=UTC)
        if created < since:
            continue
        point = await _point(repo, run)
        if point is not None:
            points.append(point)
    board = Dashboard(points[-30:], days)
    _geometry(board)
    return board


def _geometry(board: Dashboard) -> None:
    """Coordinates for the three charts (viewBox W by H), computed here, drawn by the page."""
    n = len(board.points)
    if not n:
        return
    slot = (W - PAD) / n
    bar = max(4.0, min(36.0, slot * 0.6))
    for i, p in enumerate(board.points):
        x = PAD + i * slot + (slot - bar) / 2
        total = sum(p.criteria.values()) or 1
        y: float = H
        for status in STATUSES:
            count = p.criteria[status]
            if not count:
                continue
            h = (H - 8) * count / total
            # A 2px surface gap between stacked segments.
            board.stacked.append(
                Mark(x, y - h, bar, max(h - 2, 1), status,
                     f"{p.when:%d %b %H:%M} · {count} {status}")
            )  # fmt: skip
            y -= h
    coords = []
    for i, p in enumerate(board.points):
        x = PAD + i * slot + slot / 2
        y = H - 8 - (H - 16) * p.pass_rate / 100
        coords.append(f"{x:.1f},{y:.1f}")
        board.dots.append(
            Mark(x, y, 0, 0, "dot", f"{p.when:%d %b %H:%M} · {p.passed} of {p.total} passed")
        )
    board.line = " ".join(coords)
    board.cost_max = max((p.cost for p in board.points), default=0.0) or 0.01
    for i, p in enumerate(board.points):
        h = (H - 8) * p.cost / board.cost_max
        x = PAD + i * slot + (slot - bar) / 2
        board.costs.append(
            Mark(x, H - h, bar, max(h, 1), "cost", f"{p.when:%d %b %H:%M} · ${p.cost:.2f}")
        )
