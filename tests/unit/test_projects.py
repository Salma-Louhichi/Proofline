"""Projects: created in the app, domain ownership proven before any run, runs frozen.

DNS, address lookups and HTTP are faked, so no test touches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline import tenancy
from proofline.domains import DomainVerifier, VerificationError, expected_value
from proofline.orchestrator.states import RunState
from proofline.storage.models import Project
from proofline.wiring import App

PUBLIC_IP = "93.184.215.14"


class FakeInternet:
    """TXT records, addresses and well-known files, all set by the test."""

    def __init__(self) -> None:
        self.txt: dict[str, list[str]] = {}
        self.ips: dict[str, list[str]] = {}
        self.files: dict[str, httpx.Response] = {}
        self.fetched: list[str] = []

    async def lookup_txt(self, name: str) -> list[str]:
        return self.txt.get(name, [])

    async def lookup_ips(self, host: str) -> list[str]:
        return self.ips.get(host, [PUBLIC_IP])

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.fetched.append(str(request.url))
        return self.files.get(str(request.url), httpx.Response(404))

    def verifier(self, *, allow_private: bool = False) -> DomainVerifier:
        return DomainVerifier(
            allow_private=allow_private,
            txt=self.lookup_txt,
            addresses=self.lookup_ips,
            transport=httpx.MockTransport(self.handler),
        )


@pytest.fixture
def net() -> FakeInternet:
    return FakeInternet()


# -- the verifier on its own ------------------------------------------------------------


async def test_a_txt_record_proves_the_domain(net: FakeInternet) -> None:
    net.txt["_proofline.staging.acme.com"] = [expected_value("tok")]
    found = await net.verifier().verify("https://staging.acme.com/api", "tok")
    assert (found.host, found.method) == ("staging.acme.com", "dns")


async def test_a_well_known_file_proves_the_domain(net: FakeInternet) -> None:
    url = "https://staging.acme.com:8443/.well-known/proofline-verification.txt"
    net.files[url] = httpx.Response(200, text=expected_value("tok") + "\n")
    found = await net.verifier().verify("https://staging.acme.com:8443/v1", "tok")
    assert found.method == "http"


@pytest.mark.parametrize(
    "served",
    [
        httpx.Response(200, text=expected_value("someone-else")),
        httpx.Response(302, headers={"location": "https://evil.test/token.txt"}),
        httpx.Response(200, text=expected_value("tok") + " " * 2000),  # too large
        httpx.Response(500),
    ],
)
async def test_anything_else_is_not_proof(net: FakeInternet, served: httpx.Response) -> None:
    net.txt["_proofline.acme.com"] = ["proofline-verification=wrong", "v=spf1 -all"]
    net.files["https://acme.com/.well-known/proofline-verification.txt"] = served
    verifier = net.verifier()
    with pytest.raises(VerificationError, match="no TXT record"):
        await verifier.verify("https://acme.com", "tok")
    assert "https://evil.test/token.txt" not in net.fetched  # redirects are not followed


@pytest.mark.parametrize(
    ("url", "ips"),
    [
        ("http://127.0.0.1:8000", None),
        ("http://[::1]:8000", None),
        ("http://169.254.169.254", None),  # cloud metadata
        ("https://intranet.acme.com", ["10.0.0.7"]),
        ("https://sneaky.acme.com", [PUBLIC_IP, "192.168.1.1"]),
    ],
)
async def test_private_addresses_are_refused_before_any_request(
    net: FakeInternet, url: str, ips: list[str] | None
) -> None:
    if ips is not None:
        net.ips[url.split("//")[1]] = ips
    verifier = net.verifier()
    with pytest.raises(VerificationError, match="private address"):
        await verifier.verify(url, "tok")
    assert net.fetched == []


async def test_a_local_deployment_may_allow_private_targets(net: FakeInternet) -> None:
    net.files["http://localhost:8000/.well-known/proofline-verification.txt"] = httpx.Response(
        200, text=expected_value("tok")
    )
    found = await net.verifier(allow_private=True).verify("http://localhost:8000", "tok")
    assert found.method == "http"


# -- in the app ---------------------------------------------------------------------------


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(
    tmp_path: Path, repo_root: Path, idp: FakeIdP, net: FakeInternet
) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        app.domains = net.verifier()
        yield app


@pytest.fixture
async def client(state: App) -> AsyncIterator[httpx.AsyncClient]:
    async with web_client(state) as c:
        yield c


@pytest.fixture
def inputs(state: App) -> dict[str, str]:
    shoplite = state.registry.get("shoplite")
    assert shoplite.stories is not None
    assert shoplite.openapi is not None
    return {
        "stories": shoplite.stories.read_text(encoding="utf-8"),
        "openapi": shoplite.openapi.read_text(encoding="utf-8"),
    }


async def create(
    client: httpx.AsyncClient, inputs: dict[str, str], url: str = "https://shop.acme.com"
) -> httpx.Response:
    return await client.post(
        "/settings/projects/new",
        data={"name": "Shop", "base_url": url, "test_env": "true"},
        files={
            "stories_file": ("stories.yaml", inputs["stories"].encode(), "text/yaml"),
            "openapi_file": ("openapi.json", inputs["openapi"].encode(), "application/json"),
        },
        headers=SAME,
    )


async def test_from_new_project_to_a_verified_run(
    client: httpx.AsyncClient, idp: FakeIdP, state: App, net: FakeInternet, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    form = await client.get("/settings/projects/new", params={"welcome": "1"})
    assert "Step 2 of 3" in form.text
    created = await create(client, inputs)
    assert created.status_code == 303
    assert created.headers["location"] == "/settings/projects/shop?created=1"
    page = await client.get("/settings/projects/shop")
    assert "Prove shop.acme.com is yours" in page.text
    assert "_proofline.shop.acme.com" in page.text
    assert "Start a run" not in page.text

    # Not verified: no run, whatever the browser sends.
    refused = await client.post("/settings/projects/shop/runs", headers=SAME)
    assert refused.status_code == 409
    assert "not verified" in refused.text
    failed = await client.post("/settings/projects/shop/verify", headers=SAME)
    assert failed.status_code == 400
    assert "Not verified yet" in failed.text

    token = page.text.split("proofline-verification=")[1].split('"')[0]
    net.txt["_proofline.shop.acme.com"] = [expected_value(token)]
    verified = await client.post("/settings/projects/shop/verify", headers=SAME)
    assert "shop.acme.com is verified (through the DNS record)" in verified.text

    started = await client.post(
        "/settings/projects/shop/runs", data={"plan_review": "true"}, headers=SAME
    )
    assert started.status_code == 303
    run_id = started.headers["location"].removeprefix("/review/")
    with tenancy.system():
        run = await state.repo.get_run(run_id)
    assert run.target == "shop"
    assert run.project_id is not None
    assert run.config["target"]["base_url"] == "https://shop.acme.com/"
    assert run.config["target"]["test_env"] is True
    assert run.config["inputs"]["stories"] == inputs["stories"]
    assert run.config["plan_review"] is True
    assert run.org_id != tenancy.DEFAULT_ORG


async def test_bad_files_are_explained(
    client: httpx.AsyncClient, idp: FakeIdP, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    bad = await create(client, {**inputs, "stories": "app: X\nstories: [{id: nope}]"})
    assert bad.status_code == 400
    assert "do not match the format" in bad.text
    bad = await create(client, {**inputs, "openapi": '{"openapi": "3.1.0"}'})
    assert "no &#39;paths&#39; object" in bad.text
    bad = await create(client, inputs, url="ftp://shop.acme.com")
    assert "must start with https://" in bad.text


async def test_a_new_host_has_to_be_verified_again(
    client: httpx.AsyncClient, idp: FakeIdP, state: App, net: FakeInternet, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await create(client, inputs)
    page = await client.get("/settings/projects/shop")
    token = page.text.split("proofline-verification=")[1].split('"')[0]
    net.txt["_proofline.shop.acme.com"] = [expected_value(token)]
    await client.post("/settings/projects/shop/verify", headers=SAME)
    same_host = await client.post(
        "/settings/projects/shop/edit",
        data={"name": "Shop", "base_url": "https://shop.acme.com/v2"},
        headers=SAME,
    )
    assert "Start a run" in same_host.text  # same host: still verified
    moved = await client.post(
        "/settings/projects/shop/edit",
        data={"name": "Shop", "base_url": "https://bank.example.com"},
        headers=SAME,
    )
    assert "Prove bank.example.com is yours" in moved.text
    assert "Start a run" not in moved.text


async def test_projects_are_private_to_their_organization(
    client: httpx.AsyncClient, idp: FakeIdP, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await create(client, inputs)
    await new_org(client, idp, "eve@evil.test", "Evil")
    assert "Shop" not in (await client.get("/settings/projects")).text
    assert (await client.get("/settings/projects/shop")).status_code == 404
    verify = await client.post("/settings/projects/shop/verify", headers=SAME)
    assert verify.status_code == 404
    run = await client.post("/settings/projects/shop/runs", headers=SAME)
    assert run.status_code == 404


async def test_the_api_starts_runs_of_verified_projects_only(
    client: httpx.AsyncClient, idp: FakeIdP, state: App, net: FakeInternet, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "ci@acme.test", "Acme")
    await create(client, inputs)
    keys = await client.post("/settings/api-keys", data={"name": "CI"}, headers=SAME)
    secret = keys.text.split('id="new-secret" type="text" readonly value="')[1].split('"')[0]
    auth = {"Authorization": f"Bearer {secret}"}

    unverified = await client.post("/api/runs", json={"project": "shop"}, headers=auth)
    assert unverified.status_code == 422
    assert "not verified" in unverified.json()["detail"]
    registered = await client.post("/api/runs", json={"target": "shoplite"}, headers=auth)
    assert registered.status_code == 404  # registered targets are the default org's
    both = await client.post(
        "/api/runs", json={"target": "shoplite", "project": "shop"}, headers=auth
    )
    assert both.status_code == 422
    missing = await client.post("/api/runs", json={"project": "nope"}, headers=auth)
    assert missing.status_code == 404

    page = await client.get("/settings/projects/shop")
    token = page.text.split("proofline-verification=")[1].split('"')[0]
    net.txt["_proofline.shop.acme.com"] = [expected_value(token)]
    await client.post("/settings/projects/shop/verify", headers=SAME)
    created = await client.post("/api/runs", json={"project": "shop"}, headers=auth)
    assert created.status_code == 201
    detail = await client.get(f"/api/runs/{created.json()['id']}", headers=auth)
    assert detail.json()["target"] == "shop"
    assert "inputs" not in detail.json()["config"]  # the frozen files are not echoed back


async def test_the_engine_refuses_a_run_whose_domain_is_no_longer_verified(
    client: httpx.AsyncClient, idp: FakeIdP, state: App, net: FakeInternet, inputs: dict[str, str]
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await create(client, inputs)
    page = await client.get("/settings/projects/shop")
    token = page.text.split("proofline-verification=")[1].split('"')[0]
    net.txt["_proofline.shop.acme.com"] = [expected_value(token)]
    await client.post("/settings/projects/shop/verify", headers=SAME)
    first = await client.post("/settings/projects/shop/runs", headers=SAME)
    second = await client.post("/settings/projects/shop/runs", headers=SAME)
    runs = [r.headers["location"].removeprefix("/review/") for r in (first, second)]

    with tenancy.system():
        async with state.repo.session() as s:
            project = await s.get(Project, (await state.repo.get_run(runs[0])).project_id)
            assert project is not None
            project.verified_at = None  # e.g. the host moved after the run was queued
        stopped = await state.engine.drive(runs[0])
    assert stopped.state == RunState.FAILED
    assert "not verified" in (stopped.stop_reason or "")

    # A project's inputs are written into the run's own folder, for any worker.
    with tenancy.system():
        run = await state.repo.get_run(runs[1])
    state.engine._materialize(run)
    folder = state.engine.run_dir(run) / "inputs"
    assert (folder / "stories.yaml").read_text(encoding="utf-8") == inputs["stories"]
    assert run.config["openapi"] == str(folder / "openapi.json")
    assert state.engine._target(run).name == "shop"


# -- the sample app and the guide ----------------------------------------------------


async def test_the_sample_app_is_one_click_from_a_first_run(
    client: httpx.AsyncClient, idp: FakeIdP, state: App, net: FakeInternet
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    form = await client.get("/settings/projects/new", params={"welcome": "1"})
    assert "Try the sample app" in form.text

    added = await client.post("/settings/projects/sample", headers=SAME)
    assert added.status_code == 303
    assert added.headers["location"] == "/settings/projects/shoplite-sample?created=1"
    page = await client.get(added.headers["location"])
    assert "already verified" in page.text
    assert "sample app, verified" in page.text
    assert "Start a run" in page.text
    assert net.fetched == []  # nothing to prove: the deployment chose this app

    again = await client.post("/settings/projects/sample", headers=SAME)
    assert again.headers["location"] == added.headers["location"]  # still one project

    started = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
    assert started.status_code == 303
    with tenancy.system():
        run = await state.repo.get_run(started.headers["location"].removeprefix("/review/"))
    shoplite = state.registry.get("shoplite")
    assert run.config["sample"] is True
    assert run.config["target"]["base_url"] == str(shoplite.base_url)
    assert run.config["target"]["test_env"] is True


async def test_a_sample_project_moved_to_another_host_must_be_verified(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await client.post("/settings/projects/sample", headers=SAME)
    moved = await client.post(
        "/settings/projects/shoplite-sample/edit",
        data={"name": "ShopLite", "base_url": "https://someone-else.example"},
        headers=SAME,
    )
    assert moved.status_code in (200, 303)
    refused = await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
    assert refused.status_code == 409


async def test_only_managers_add_the_sample_and_only_when_the_deployment_has_one(
    client: httpx.AsyncClient, idp: FakeIdP, state: App
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    cross_site = await client.post("/settings/projects/sample")
    assert cross_site.status_code == 403
    state.registry.targets = [t for t in state.registry.targets if t.name != "shoplite"]
    missing = await client.post("/settings/projects/sample", headers=SAME)
    assert missing.status_code == 404
    form = await client.get("/settings/projects/new")
    assert "Try the sample app" not in form.text


async def test_the_guide_explains_the_flow_signed_in_or_not(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    public = await client.get("/guide")
    assert public.status_code == 200
    assert "only files what you approve" in public.text
    assert "AC-01.1" in public.text  # a real example of user stories
    assert "Sign in to start" in public.text
    await new_org(client, idp, "owner@acme.test", "Acme")
    signed_in = await client.get("/guide")
    assert "Try the sample shop" in signed_in.text
    assert "1 of 5 first steps done" in signed_in.text
    assert 'role="tab"' in signed_in.text  # the run stages


async def test_the_checklist_ticks_itself_and_can_be_hidden(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    first = await client.get("/review")
    assert "Getting started · 1 of 5 done" in first.text
    assert "Next: add an application" in first.text
    assert 'data-tour-name="reviews" data-tour-auto' in first.text
    assert "/static/tour.js" in first.text

    await client.post("/settings/projects/sample", headers=SAME)
    after = await client.get("/review")
    assert "Getting started · 2 of 5 done" in after.text
    assert "Next: start a run" in after.text
    assert 'href="/settings/projects/shoplite-sample"' in after.text

    client.cookies.set("proofline_start", "hidden")
    hidden = await client.get("/review")
    assert "Getting started" not in hidden.text
    guide = await client.get("/guide")
    assert "show the list on Reviews" in guide.text


async def test_a_new_project_shows_its_setup_steps_until_the_first_run(
    client: httpx.AsyncClient, idp: FakeIdP
) -> None:
    await new_org(client, idp, "owner@acme.test", "Acme")
    await client.post("/settings/projects/sample", headers=SAME)
    page = await client.get("/settings/projects/shoplite-sample")
    assert "Project setup · 2 of 5" in page.text  # described, and the sample is proven
    assert "Next: give tests a way to sign in" in page.text
    assert 'href="#access"' in page.text
    await client.post("/settings/projects/shoplite-sample/runs", headers=SAME)
    after = await client.get("/settings/projects/shoplite-sample")
    assert "Project setup" not in after.text  # it has done its job
