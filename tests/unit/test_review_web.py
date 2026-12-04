"""Review endpoints (JSON) and review pages (HTML + HTMX)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from fakes import KEYS, PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.orchestrator.states import RunState
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App

TOKEN = "review-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
API_ONLY = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path) -> AsyncIterator[App]:
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(
        _env_file=None,
        api_token=SecretStr(TOKEN),
        llm_model="fake",
        approval_private_key=SecretStr(KEYS[0]),
    )
    engine = make_engine_for(
        repo,
        registry,
        tmp_path,
        ScriptedLLM([API_ONLY, *[author] * 20]),
        FakeSandbox(failing={"test_tc001_x"}),
    )
    yield App(settings, repo, registry, engine)
    await repo.engine.dispose()


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://proofline") as c,
    ):
        yield c


async def awaiting(state: App) -> str:
    run_id = await new_run(state.repo, state.registry, publish_tests=True)
    run = await state.engine.drive(run_id)
    assert run.state == RunState.AWAITING_APPROVAL
    return run_id


async def test_json_review_flow(client: httpx.AsyncClient, state: App) -> None:
    run_id = await awaiting(state)
    review = (await client.get(f"/api/runs/{run_id}/review", headers=AUTH)).json()
    assert len(review["bugs"]) == 1
    assert review["test_pr"]["decision"] is None
    bug_id = review["bugs"][0]["id"]
    r = await client.post(
        f"/api/runs/{run_id}/bugs/{bug_id}/decision",
        headers=AUTH,
        json={"decision": "approve", "approver": "salma"},
    )
    assert r.status_code == 200
    again = await client.post(
        f"/api/runs/{run_id}/bugs/{bug_id}/decision", headers=AUTH, json={"decision": "approve"}
    )
    assert again.status_code == 409
    r = await client.post(
        f"/api/runs/{run_id}/test-pr/decision", headers=AUTH, json={"decision": "reject"}
    )
    assert r.json()["state"] == "publishing"
    assert (
        await client.post(
            "/api/runs/nope/test-pr/decision", headers=AUTH, json={"decision": "reject"}
        )
    ).status_code == 404
    assert (await client.get(f"/api/runs/{run_id}/review")).status_code == 401


async def test_pages_require_sign_in(client: httpx.AsyncClient) -> None:
    r = await client.get("/review")
    assert r.status_code == 303
    assert r.headers["location"] == "/review/login"
    bad = await client.post(
        "/review/login",
        data={"name": "x", "token": "wrong"},
        headers={"origin": "http://proofline"},
    )
    assert bad.status_code == 401


async def test_cross_site_posts_are_refused(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/review/login",
        data={"name": "x", "token": TOKEN},
        headers={"origin": "https://evil.example"},
    )
    assert r.status_code == 403
    r = await client.post("/review/login", data={"name": "x", "token": TOKEN})
    assert r.status_code == 403  # no Origin or Referer at all


async def test_review_pages_end_to_end(client: httpx.AsyncClient, state: App) -> None:
    run_id = await awaiting(state)
    same = {"origin": "http://proofline"}
    r = await client.post("/review/login", data={"name": "Salma", "token": TOKEN}, headers=same)
    assert r.status_code == 303
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()

    index = await client.get("/review")
    assert run_id in index.text
    page = await client.get(f"/review/{run_id}")
    assert "Discount is truncated instead of rounded" in page.text
    assert "/review/static/htmx.min.js" in page.text

    bug_id = (await state.repo.bug_reports(run_id))[0].id
    # Every link and form on the page carries the run id (the bug cards once rendered
    # /review//bugs/1 and /review//artifact?..., which answer 404).
    assert f'hx-post="/review/{run_id}/bugs/{bug_id}"' in page.text
    assert "/review//" not in page.text
    card = await client.post(
        f"/review/{run_id}/bugs/{bug_id}",
        data={"decision": "approve", "title": "Rounded down discount", "body": "edited body"},
        headers=same,
    )
    assert "approved" in card.text
    assert "hx-post" not in card.text  # no more buttons
    stored = (await state.repo.bug_reports(run_id))[0]
    assert (stored.title, stored.body, stored.status) == (
        "Rounded down discount",
        "edited body",
        "approved",
    )
    approvals = await state.repo.approvals(run_id)
    assert approvals[0].approver == "Salma"

    pr = await client.post(f"/review/{run_id}/test-pr", data={"decision": "approve"}, headers=same)
    assert "Test pull request approved." in pr.text
    assert (await state.repo.get_run(run_id)).state == RunState.PUBLISHING

    source = await client.get(f"/review/{run_id}/files/us08/test_us08.py")
    assert "def test_tc001_x" in source.text
    assert (await client.get(f"/review/{run_id}/files/../../etc/passwd")).status_code == 404
    assert (
        await client.get(f"/review/{run_id}/artifact", params={"path": "../../../etc/passwd"})
    ).status_code == 404
    assert (await client.get("/review/static/htmx.min.js")).status_code == 200


def test_keys_generate_cli(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from proofline.cli import app

    env = tmp_path / ".env"
    env.write_text("OTHER=1\n")
    result = CliRunner().invoke(app, ["keys", "generate", "--env-file", str(env)])
    assert result.exit_code == 0
    text = env.read_text()
    assert "PROOFLINE_APPROVAL_PRIVATE_KEY=" in text
    assert "PROOFLINE_APPROVAL_PUBLIC_KEY=" in text
    assert oct(env.stat().st_mode)[-3:] == "600"
    again = CliRunner().invoke(app, ["keys", "generate", "--env-file", str(env)])
    assert "nothing" in again.output
    assert env.read_text() == text


async def test_waiting_runs_are_listed_however_many_runs_came_after(
    client: httpx.AsyncClient, state: App
) -> None:
    old = await awaiting(state)
    newer = [await new_run(state.repo, state.registry) for _ in range(60)]
    same = {"origin": "http://proofline"}
    await client.post("/review/login", data={"name": "Salma", "token": TOKEN}, headers=same)
    index = (await client.get("/review")).text
    waiting, recent = index.split("<h2>Recent</h2>")
    assert old in waiting
    assert old not in recent
    assert newer[-1] in recent
    assert newer[0] not in index  # only the 50 most recent runs are listed below
