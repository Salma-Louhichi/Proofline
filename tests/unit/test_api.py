from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from fakes import FakeSandbox, ScriptedLLM, make_engine_for
from proofline.api.app import create_app
from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.orchestrator.states import RunState
from proofline.storage.repo import Repository, make_engine
from proofline.wiring import App

TOKEN = "test-token-123"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path) -> AsyncIterator[App]:
    repo = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repo.create_schema()
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    settings = Settings(_env_file=None, api_token=SecretStr(TOKEN), llm_model="fake")
    engine = make_engine_for(repo, registry, tmp_path, ScriptedLLM([]), FakeSandbox())
    yield App(settings, repo, registry, engine)
    await repo.engine.dispose()


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://api") as c:
            yield c


async def test_health_needs_no_token(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/health")).json()["status"] == "ok"


@pytest.mark.parametrize(
    "headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}]
)
async def test_every_run_route_requires_the_token(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    for method, url in [("GET", "/api/runs"), ("POST", "/api/runs"), ("GET", "/api/runs/x"),
                        ("POST", "/api/runs/x/cancel"), ("GET", "/api/runs/x/report")]:  # fmt: skip
        r = await client.request(method, url, headers=headers, json={"target": "shoplite"})
        assert r.status_code == 401, (method, url)


async def test_api_fails_closed_without_a_configured_token(state: App) -> None:
    state.settings.api_token = None
    app = create_app(state)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://a") as c,
    ):
        # Without the token, the old value is just a wrong key (organizations' keys
        # still work; see test_tenancy_web.py).
        assert (await c.get("/api/runs", headers=AUTH)).status_code == 401


async def test_create_inspect_and_cancel_a_run(client: httpx.AsyncClient, state: App) -> None:
    r = await client.post("/api/runs", headers=AUTH, json={"target": "shoplite", "max_usd": 0.5})
    assert r.status_code == 201
    run = r.json()
    assert run["state"] == "queued"

    detail = (await client.get(f"/api/runs/{run['id']}", headers=AUTH)).json()
    assert detail["config"]["max_usd"] == 0.5
    assert detail["config"]["model"] == "fake"
    assert [e["kind"] for e in detail["events"]] == ["created"]
    assert detail["plan_cases"] is None

    listed = (await client.get("/api/runs", headers=AUTH)).json()
    assert [x["id"] for x in listed] == [run["id"]]

    assert (await client.get(f"/api/runs/{run['id']}/report", headers=AUTH)).status_code == 409
    assert (await client.get(f"/api/runs/{run['id']}/results", headers=AUTH)).status_code == 409

    cancelled = await client.post(f"/api/runs/{run['id']}/cancel", headers=AUTH)
    assert cancelled.status_code == 202
    assert cancelled.json()["cancel_requested"] is True
    final = await state.engine.drive(run["id"])
    assert final.state == RunState.CANCELLED


async def test_report_and_results_once_finished(client: httpx.AsyncClient, state: App) -> None:
    run = (await client.post("/api/runs", headers=AUTH, json={"target": "shoplite"})).json()
    await state.repo.update_run(run["id"], report="# done", execution={"cases": [{"name": "t"}]})
    report = await client.get(f"/api/runs/{run['id']}/report", headers=AUTH)
    assert report.text == "# done"
    assert report.headers["content-type"].startswith("text/markdown")
    assert (await client.get(f"/api/runs/{run['id']}/results", headers=AUTH)).json() == [
        {"name": "t"}
    ]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({"target": "production"}, "not registered"),
        ({"target": "shoplite", "model": "mystery"}, "no price"),
        ({"target": "shoplite", "max_usd": 50}, "less than or equal"),
        ({"target": "shoplite", "max_usd": 0}, "greater than"),
    ],
)
async def test_invalid_runs_are_refused(
    client: httpx.AsyncClient, body: dict[str, object], fragment: str
) -> None:
    r = await client.post("/api/runs", headers=AUTH, json=body)
    assert r.status_code == 422
    assert fragment in r.text


async def test_unknown_run_is_404(client: httpx.AsyncClient) -> None:
    for url in ["/api/runs/nope", "/api/runs/nope/report"]:
        assert (await client.get(url, headers=AUTH)).status_code == 404
    assert (await client.post("/api/runs/nope/cancel", headers=AUTH)).status_code == 404
