"""Approved bugs filed where each project's team works: Jira, Linear or GitHub,
with the project's own token, and a clear state when filing is not possible."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from fakes import KEYS, PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import tenancy
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry, TrackerConfig
from proofline.mcp_servers import tracker as tr
from proofline.orchestrator.states import RunState
from proofline.review import decide_bug
from proofline.storage.models import Project
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"kind": "jira", "site": "https://acme.atlassian.net"}, "project_key, email"),
        ({"kind": "linear"}, "team_id"),
        ({"kind": "github"}, "repo"),
        ({"kind": "jira", "site": "http://plain.example", "project_key": "S", "email": "a@b"},
         "pattern"),
    ],
)  # fmt: skip
def test_a_tracker_needs_its_details(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        TrackerConfig.model_validate(values)


async def test_jira_gets_a_bug_with_the_approved_text(tmp_path: Path) -> None:
    sent: list[httpx.Request] = []

    def jira(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(201, json={"key": "SHOP-42"})

    client = httpx.AsyncClient(
        base_url="https://acme.atlassian.net", transport=httpx.MockTransport(jira),
        headers={"Authorization": "Basic " + base64.b64encode(b"qa@acme.test:tok").decode()},
    )  # fmt: skip
    backend = tr.JiraBackend("https://acme.atlassian.net", "SHOP", "qa@acme.test", "tok", client)
    url = await backend.file_issue("Total is wrong", "Steps\n\n```\nGET /cart\n```", ["proofline"])
    assert url == "https://acme.atlassian.net/browse/SHOP-42"
    fields = json.loads(sent[0].content)["fields"]
    assert fields["project"] == {"key": "SHOP"}
    assert fields["issuetype"] == {"name": "Bug"}
    assert [b["type"] for b in fields["description"]["content"]] == ["paragraph", "codeBlock"]
    assert sent[0].headers["Authorization"].startswith("Basic ")

    refused = tr.JiraBackend(
        "https://acme.atlassian.net", "SHOP", "qa@acme.test", "tok",
        httpx.AsyncClient(base_url="https://x", transport=httpx.MockTransport(
            lambda r: httpx.Response(401, text="Unauthorized"))),
    )  # fmt: skip
    with pytest.raises(ToolError, match="Jira: 401"):
        await refused.file_issue("t", "b", [])
    with pytest.raises(ToolError, match="no pull requests"):
        await refused.open_pr("b", "t", "b", {})


async def test_linear_gets_an_issue_in_the_team() -> None:
    def linear(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["variables"]["input"]["teamId"] == "team-1"
        assert request.headers["Authorization"] == "lin_key"
        return httpx.Response(200, json={"data": {"issueCreate": {
            "success": True, "issue": {"url": "https://linear.app/acme/issue/ENG-9"}}}})  # fmt: skip

    client = httpx.AsyncClient(base_url="https://api.linear.app",
                               transport=httpx.MockTransport(linear),
                               headers={"Authorization": "lin_key"})  # fmt: skip
    backend = tr.LinearBackend("team-1", "lin_key", client)
    assert await backend.file_issue("t", "b", []) == "https://linear.app/acme/issue/ENG-9"
    failing = tr.LinearBackend("team-1", "k", httpx.AsyncClient(
        base_url="https://x", transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"errors": [{"message": "bad team"}]}))))  # fmt: skip
    with pytest.raises(ToolError, match="bad team"):
        await failing.file_issue("t", "b", [])


def test_the_backend_and_its_token_are_chosen_per_project(tmp_path: Path) -> None:
    assert isinstance(tr.backend_for(TrackerConfig(), None, tmp_path), tr.LocalBackend)
    jira = TrackerConfig(kind="jira", site="https://a.atlassian.net", project_key="S", email="e@x")
    with pytest.raises(ToolError, match="no token"):
        tr.backend_for(jira, None, tmp_path)
    backend = tr.backend_for(jira, "tok", tmp_path)
    assert isinstance(backend, tr.JiraBackend)
    assert isinstance(backend.fallback, tr.LocalBackend)  # the test suite stays in Proofline
    deployment = {"PROOFLINE_TRACKER_GITHUB_TOKEN": "operator-token"}
    assert tr.token_from(deployment) == "operator-token"  # registered targets
    # A customer's project never borrows the deployment's GitHub token.
    assert tr.token_from({**deployment, "PROOFLINE_TRACKER_SCOPE": "project"}) is None
    project = {**deployment, "PROOFLINE_TRACKER_SCOPE": "project", "PROOFLINE_TRACKER_TOKEN": "t"}
    assert tr.token_from(project) == "t"


# -- publishing that cannot reach the tracker ----------------------------------------------


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


async def test_an_unreachable_tracker_leaves_the_approval_and_says_why(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    api_only = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}
    run_id = await new_run(repo, registry)
    engine = make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([api_only, *[author] * 20]),
        FakeSandbox(failing={"test_tc001_x"}),
    )  # fmt: skip
    await engine.drive(run_id)
    [bug] = await repo.bug_reports(run_id)
    settings = Settings(_env_file=None, approval_private_key=SecretStr(KEYS[0]))
    await decide_bug(repo, settings, run_id, bug.id, "approve", "salma")

    class Offline:
        async def file_issue(self, title: str, body: str, labels: list[str]) -> str:
            raise ToolError("Jira: ConnectTimeout")

        async def open_pr(self, *args: object) -> str:
            raise ToolError("offline")

    def offline_tracker(**kwargs: object) -> object:
        return tr.build_server(
            run_id=run_id, public_key=KEYS[1], backend=Offline(), labels=["proofline"]
        )

    engine.servers.tracker = offline_tracker  # type: ignore[method-assign,assignment]
    final = await engine.drive(run_id)
    assert final.state == RunState.CLOSED  # nothing filed, but the run finished cleanly
    [kept] = await repo.bug_reports(run_id)
    assert kept.status == "approved"
    assert "Jira: ConnectTimeout" in kept.attachments["publish_error"]
    assert "publish_failed" in [e.kind for e in await repo.events(run_id)]


# -- in the app --------------------------------------------------------------------------


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        app.settings.session_secret = SecretStr("s" * 48)
        app.engine.settings = app.settings
        yield app


async def test_a_project_files_into_its_own_jira(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        await client.post("/settings/projects/sample", headers=SAME)
        form = {"kind": "jira", "site": "https://acme.atlassian.net/", "project_key": "shop",
                "email": "qa@acme.test"}  # fmt: skip
        missing = await client.post("/settings/projects/shoplite-sample/tracker", data=form,
                                    headers=SAME)  # fmt: skip
        assert missing.status_code == 400
        assert "Give the jira token" in missing.text
        saved = await client.post("/settings/projects/shoplite-sample/tracker",
                                  data={**form, "token": "jira-tok"}, headers=SAME)  # fmt: skip
        assert "Approved bugs are now filed in Jira (SHOP)" in saved.text
        assert "jira-tok" not in saved.text
        kept = await client.post("/settings/projects/shoplite-sample/tracker", data=form,
                                 headers=SAME)  # fmt: skip
        assert "filed in Jira" in kept.text  # an empty token keeps the stored one
        started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
    run_id = started.headers["location"].removeprefix("/review/")
    with tenancy.system():
        async with state.repo.session() as s:
            project = await s.scalar(select(Project).where(Project.slug == "shoplite-sample"))
        assert project is not None
        assert project.tracker == {"kind": "jira", "tests_path": "tests/proofline",
                                   "labels": ["proofline", "bug"],
                                   "site": "https://acme.atlassian.net", "project_key": "SHOP",
                                   "email": "qa@acme.test"}  # fmt: skip
        assert "jira-tok" not in (project.tracker_sealed or "")
        run = await state.repo.get_run(run_id)
        assert run.config["target"]["tracker"]["kind"] == "jira"
        assert "jira-tok" not in json.dumps(run.config)
        assert await state.engine._tracker_token(run) == "jira-tok"
