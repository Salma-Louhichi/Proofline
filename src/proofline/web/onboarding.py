"""Getting started: where a new organization stands, from its own data.

The checklist is computed on every visit, so a step is ticked by doing it, not
by clicking "done". It shows on the Reviews page until every step is done or
the person hides it, and the guide shows the same progress.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from proofline import projects
from proofline.orchestrator.states import RunState

if TYPE_CHECKING:
    from proofline.web.auth import Viewer
    from proofline.wiring import App

HIDE_COOKIE = "proofline_start"  # "hidden": the checklist stays off the Reviews page

_RESULTS = {
    RunState.AWAITING_APPROVAL,
    RunState.PUBLISHING,
    RunState.PUBLISHED,
    RunState.CLOSED,
    RunState.COMPLETED,
}


@dataclass(frozen=True)
class Step:
    key: str
    title: str
    text: str
    done: bool
    href: str
    action: str


@dataclass(frozen=True)
class Progress:
    steps: list[Step]

    @property
    def done(self) -> int:
        return sum(step.done for step in self.steps)

    @property
    def complete(self) -> bool:
        return self.done == len(self.steps)

    @property
    def percent(self) -> int:
        return round(100 * self.done / len(self.steps))

    @property
    def next(self) -> Step | None:
        return next((step for step in self.steps if not step.done), None)


async def progress(app: App, person: Viewer) -> Progress:
    assert person.org is not None
    org = person.org
    items = await app.accounts.projects(org.id)
    runs = await app.repo.list_runs(50)
    ready = next((p for p in items if projects.is_verified(p)), None)
    finished = next((r for r in runs if r.state in _RESULTS), None)
    latest = finished or (runs[0] if runs else None)
    steps = [
        Step("org", "Create your organization", f"{org.name} is ready.", True,
             "/settings/members", "Open settings"),
        Step("project", "Add an application",
             "Try the sample shop, or describe your own app with user stories.",
             bool(items), "/settings/projects/new", "Add a project"),
        Step("run", "Start a run",
             "The agents plan, write and run tests against your application.",
             bool(runs),
             f"/settings/projects/{ready.slug}" if ready else "/settings/projects",
             "Start a run"),
        Step("review", "Review the results",
             "Read the drafted bug reports and approve or reject them.",
             finished is not None,
             f"/review/{latest.id}" if latest else "/review",
             "Open the run"),
    ]  # fmt: skip
    if person.can_manage:
        members = await app.accounts.members(org.id)
        invited = await app.accounts.invitations(org.id)
        steps.append(
            Step("team", "Invite your team",
                 "Reviewers approve reports; viewers follow along.",
                 len(members) > 1 or bool(invited), "/settings/members", "Invite someone")
        )  # fmt: skip
    return Progress(steps)
