"""What a person takes away from a run: the report, each bug report, and one zip
with everything (report, bug reports, the generated tests, the raw results).

Every file is built from the database for the signed-in person's organization;
nothing is read from the worker's disk, so it works wherever the run happened.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, HTTPException, Path, Request
from fastapi.responses import Response

from proofline.storage.repo import RunNotFoundError
from proofline.web.auth import app_of, require

if TYPE_CHECKING:
    from proofline.storage.models import BugReport, Run

router = APIRouter(prefix="/review/{run_id}/download", include_in_schema=False)
RunId = Annotated[str, Path(pattern=r"^[\w-]{1,64}$")]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60] or "bug"


def bug_markdown(run: Run, bug: BugReport) -> str:
    refs = " · ".join(x for x in (bug.story_id, bug.criterion_id) if x)
    head = [
        f"# {bug.title}",
        "",
        f"- Severity: **{bug.severity}**",
        f"- Requirement: {refs or 'n/a'}",
        f"- Status: {bug.status}",
        f"- Run: {run.id} ({run.target})",
        "",
    ]
    return "\n".join(head) + bug.body.strip() + "\n"


def _file(body: str | bytes, name: str, media: str) -> Response:
    return Response(
        body,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


async def _run(request: Request, run_id: str) -> Run:
    await require(request)
    try:
        return await app_of(request).repo.get_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(404, "run not found") from exc


@router.get("/report.md")
async def report(request: Request, run_id: RunId) -> Response:
    run = await _run(request, run_id)
    if not run.report:
        raise HTTPException(409, f"the run is {run.state}; its report is not written yet")
    return _file(run.report, f"proofline-{run.id}-report.md", "text/markdown; charset=utf-8")


@router.get("/bugs/{bug_id}.md")
async def bug(request: Request, run_id: RunId, bug_id: int) -> Response:
    run = await _run(request, run_id)
    found = next(
        (b for b in await app_of(request).repo.bug_reports(run.id) if b.id == bug_id), None
    )
    if found is None:
        raise HTTPException(404, "no such bug report")
    name = f"proofline-{run.id}-bug-{found.id}-{_slug(found.title)}.md"
    return _file(bug_markdown(run, found), name, "text/markdown; charset=utf-8")


@router.get("/run.zip")
async def everything(request: Request, run_id: RunId) -> Response:
    run = await _run(request, run_id)
    repo = app_of(request).repo
    buffer = io.BytesIO()
    root = f"proofline-{run.id}"
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if run.report:
            archive.writestr(f"{root}/report.md", run.report)
        for found in await repo.bug_reports(run.id):
            archive.writestr(
                f"{root}/bugs/{found.id:03d}-{_slug(found.title)}.md", bug_markdown(run, found)
            )
        for path, source in (await repo.test_files(run.id)).items():
            # Paths come from generated code: keep them inside tests/.
            parts = [p for p in PurePosixPath(path).parts if p not in ("/", ".", "..")]
            archive.writestr(f"{root}/tests/{'/'.join(parts)}", source)
        if run.execution:
            archive.writestr(f"{root}/results.json", json.dumps(run.execution, indent=2))
        if run.plan:
            archive.writestr(f"{root}/plan.json", json.dumps(run.plan, indent=2))
    return _file(buffer.getvalue(), f"{root}.zip", "application/zip")
