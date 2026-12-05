"""One sandbox network per run: what is created, what joins it, what is removed.

Docker is faked: the tests check the exact commands. tests/integration has the
same isolation checked against a real Docker daemon.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, make_engine_for, new_run
from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import Target, TargetRegistry
from proofline.orchestrator.engine import StdioToolServers
from proofline.orchestrator.states import RunState
from proofline.runner.network import (
    EGRESS_NETWORK,
    RunNetworks,
    gateway_command,
    gateway_name,
    network_name,
)
from proofline.storage.repo import Repository, make_engine

SHOP = Target(name="shop", owner="Acme", base_url="https://shop.acme.com", test_env=True)
LOCAL = Target(name="shoplite", owner="Ops", base_url="http://shoplite:8000", test_env=True)


class FakeDocker:
    """Records every command; networks and containers are what the test says exist."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.networks: set[str] = {"proofline-sandbox"}
        self.containers: list[dict[str, Any]] = []
        self.attached: dict[str, list[str]] = {}

    async def __call__(self, *args: str) -> tuple[int, str]:
        self.calls.append(args)
        match args:
            case ("network", "inspect", name, *rest):
                if name not in self.networks:
                    return 1, f"Error: No such network: {name}"
                return 0, " ".join(self.attached.get(name, [])) if rest else "[{}]"
            case ("network", "create", *_, name):
                self.networks.add(name)
            case ("network", "rm", name):
                self.networks.discard(name)
            case ("network", "connect", "--alias", _alias, name, container):
                self.attached.setdefault(name, []).append(container)
            case ("ps", "-q", "--filter", _):
                return 0, "\n".join(c["Id"] for c in self.containers)
            case ("inspect", *_ids):
                return 0, json.dumps(self.containers)
        return 0, ""

    def ran(self, *prefix: str) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c[: len(prefix)] == prefix]


def on_shared_network(name: str, alias: str) -> dict[str, Any]:
    return {
        "Id": f"id-{name}",
        "Name": f"/{name}",
        "NetworkSettings": {"Networks": {"proofline-sandbox": {"Aliases": [alias]}}},
    }


def networks(docker: FakeDocker, ips: list[str] | None = None, **kwargs: Any) -> RunNetworks:
    async def resolve(host: str) -> list[str]:
        return ips if ips is not None else ["93.184.215.14"]

    return RunNetworks(docker=docker, resolve=resolve, **kwargs)


async def test_a_run_network_is_internal_and_labelled_with_its_customer() -> None:
    docker = FakeDocker()
    name = await networks(docker).ensure(
        run_id="r1", org_id="org_acme", target=SHOP, registered=False
    )
    assert name == network_name("r1") == "proofline-run-r1"
    create = docker.ran("network", "create", "--internal")
    assert create == [
        ("network", "create", "--internal", "--label", "proofline.run=true",
         "--label", "proofline.run_id=r1", "--label", "proofline.org=org_acme", name),
    ]  # fmt: skip


async def test_an_internet_app_is_reached_through_a_gateway_to_one_checked_address() -> None:
    docker = FakeDocker()
    await networks(docker).ensure(run_id="r1", org_id="org_acme", target=SHOP, registered=False)
    assert docker.ran("network", "create", "--label", "proofline.managed=true", EGRESS_NETWORK)
    [run] = docker.ran("run", "-d")
    assert run[-2:] == ("TCP-LISTEN:443,fork,reuseaddr", "TCP4:93.184.215.14:443")
    assert run[run.index("--network") : run.index("--network") + 2] == ("--network", EGRESS_NETWORK)
    assert docker.ran("network", "connect", "--alias", "shop.acme.com", "proofline-run-r1",
                      gateway_name("r1"))  # fmt: skip
    assert not docker.ran("ps")  # a customer's app is never looked up among local containers


async def test_a_registered_container_target_joins_the_run_network_under_its_name() -> None:
    docker = FakeDocker()
    docker.containers = [
        on_shared_network("other-customer-app", "other"),
        on_shared_network("qaforge-shoplite-1", "shoplite"),
    ]
    await networks(docker).ensure(run_id="r2", org_id="org_default", target=LOCAL, registered=True)
    assert docker.ran("network", "connect") == [
        ("network", "connect", "--alias", "shoplite", "proofline-run-r2", "id-qaforge-shoplite-1")
    ]  # only the target: the other container stays off the run's network
    assert not docker.ran("run")


@pytest.mark.parametrize("address", ["10.0.0.7", "127.0.0.1", "169.254.169.254", "fd00::1"])
async def test_a_project_whose_dns_now_points_inside_is_refused_and_cleaned_up(
    address: str,
) -> None:
    docker = FakeDocker()
    with pytest.raises(PolicyViolation, match="private address"):
        await networks(docker, ips=[address]).ensure(
            run_id="r3", org_id="org_acme", target=SHOP, registered=False
        )
    assert not docker.ran("run")
    assert "proofline-run-r3" not in docker.networks  # nothing left behind


async def test_registered_targets_may_be_private_and_local_use_may_allow_it() -> None:
    docker = FakeDocker()
    await networks(docker, ips=["10.0.0.7"]).ensure(
        run_id="r4", org_id="org_default", target=LOCAL, registered=True
    )
    assert docker.ran("run", "-d")  # not on the shared network: through a gateway
    docker = FakeDocker()
    await networks(docker, ips=["10.0.0.7"], allow_private=True).ensure(
        run_id="r5", org_id="org_acme", target=SHOP, registered=False
    )
    assert docker.ran("run", "-d")


async def test_ensure_is_idempotent_and_remove_detaches_everything() -> None:
    docker = FakeDocker()
    net = networks(docker)
    await net.ensure(run_id="r6", org_id="o", target=SHOP, registered=False)
    await net.ensure(run_id="r6", org_id="o", target=SHOP, registered=False)
    assert len(docker.ran("network", "create", "--internal")) == 1
    await net.remove("r6")
    assert docker.ran("rm", "-f", gateway_name("r6"))
    assert docker.ran("network", "disconnect", "-f", "proofline-run-r6", gateway_name("r6"))
    assert "proofline-run-r6" not in docker.networks
    await net.remove("r6")  # already gone: no error


def test_the_gateway_is_unprivileged_and_handles_ipv6() -> None:
    command = gateway_command(run_id="r", org_id="o", address="2606:2800::1", port=8443)
    assert command[-1] == "TCP6:[2606:2800::1]:8443"
    for flag in ("--read-only", "no-new-privileges", "65534:65534", "proofline.org=o"):
        assert flag in command
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert gateway_name("r").startswith("proofline-run-r")  # so the reaper removes it


def test_tools_use_the_run_network_when_enabled(tmp_path: Path) -> None:
    class R:
        id = "r7"

    servers = StdioToolServers(tmp_path / "targets.yaml", per_run_network=True)
    assert servers.network(R()) == "proofline-run-r7"  # type: ignore[arg-type]
    assert "proofline-run-r7" in servers.browser(run=R(), target=SHOP).args  # type: ignore[arg-type,union-attr]
    shared = StdioToolServers(tmp_path / "targets.yaml")
    assert shared.network(R()) == "proofline-sandbox"  # type: ignore[arg-type]


# -- the engine builds the network for sandbox steps and removes it after ----------------


class RecordingNetworks:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def ensure(self, *, run_id: str, org_id: str, target: Target, registered: bool) -> str:
        self.events.append(("ensure", target.name))
        return network_name(run_id)

    async def remove(self, run_id: str) -> None:
        self.events.append(("remove", run_id))


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


async def test_the_engine_builds_the_network_per_run_and_removes_it(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    engine = make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([PLAN, *[author] * 20]), FakeSandbox()
    )
    recorder = RecordingNetworks()
    engine.networks = recorder  # type: ignore[assignment]
    run_id = await new_run(repo, registry)
    run = await engine.drive(run_id)
    assert run.state == RunState.COMPLETED
    assert ("ensure", "shoplite") in recorder.events
    assert recorder.events[0][0] == "ensure"  # nothing before the first sandbox step
    assert recorder.events[-1] == ("remove", run_id)  # always the last thing
