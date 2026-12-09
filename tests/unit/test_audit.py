"""The audit log (QA 11): what is recorded, who sees it, and the exports."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from idp import SAME, FakeIdP, new_org, sign_in, sso_app, web_client
from proofline import audit
from proofline.storage.models import AuditEvent
from proofline.wiring import App


def test_a_csv_export_cannot_carry_spreadsheet_formulas() -> None:
    from datetime import UTC, datetime

    event = AuditEvent(at=datetime(2026, 12, 10, tzinfo=UTC), actor='=HYPERLINK("x")',
                       action="project.created", target="+1", detail={"a": 1})  # fmt: skip
    rows = list(csv.reader(io.StringIO(audit.to_csv([event]))))
    assert rows[0] == ["at", "actor", "action", "target", "detail"]
    assert rows[1][1].startswith("'=")
    assert rows[1][3] == "'+1"
    assert json.loads(audit.to_json([event]))[0]["at"] == "2026-12-10T00:00:00Z"


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def test_actions_are_recorded_listed_and_exported(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
        await client.post("/settings/members/invite",
                          data={"email": "rev@acme.test", "role": "reviewer"}, headers=SAME)  # fmt: skip
        await client.post("/settings/api-keys", data={"name": "CI"}, headers=SAME)

        page = await client.get("/settings/audit")
        assert page.status_code == 200
        for action in ("organization.created", "project.sample_added", "run.started",
                       "member.invited", "api_key.created"):  # fmt: skip
            assert action in page.text, action
        assert "Owner &lt;owner@acme.test&gt;" in page.text

        only_runs = await client.get("/settings/audit", params={"action": "run."})
        assert "run.started" in only_runs.text
        assert "api_key.created" not in only_runs.text

        exported = await client.get("/settings/audit/export", params={"format": "csv"})
        assert exported.headers["content-disposition"].startswith("attachment;")
        rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert {"member.invited", "run.started"} <= {r["action"] for r in rows}
        as_json = await client.get("/settings/audit/export", params={"format": "json"})
        assert any(e["action"] == "api_key.created" for e in as_json.json())
        assert (
            await client.get("/settings/audit/export", params={"format": "xml"})
        ).status_code == 422
        bad_date = await client.get("/settings/audit", params={"since": "yesterday"})
        assert bad_date.status_code == 422
        again = await client.get("/settings/audit", params={"action": "audit."})
        assert "audit.exported" in again.text  # exporting is itself recorded

        # Another organization sees nothing of Acme's log; a reviewer cannot open it.
        await new_org(client, idp, "boss@globex.test", "Globex")
        theirs = await client.get("/settings/audit")
        assert "owner@acme.test" not in theirs.text
        await sign_in(client, idp, "rev@acme.test")
        assert (await client.get("/settings/audit")).status_code == 403
