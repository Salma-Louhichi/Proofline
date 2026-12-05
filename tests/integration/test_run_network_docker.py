"""Per-run networks against a real Docker daemon.

Two small web servers stand in for two customers' apps on the shared sandbox
network. A run's network reaches its own target and nothing else; the gateway
forwards to one address only; removal leaves nothing behind.
"""

from __future__ import annotations

import shutil
import subprocess
import uuid
from collections.abc import Iterator

import pytest

from proofline.guardrails.targets import Target
from proofline.runner.network import EGRESS_NETWORK, RunNetworks, gateway_name, network_name

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker"),
]

BUSYBOX = "busybox:1.37"


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        raise RuntimeError(done.stderr)
    return done.stdout.strip()


def serve(name: str, network: str, alias: str, text: str) -> None:
    docker(
        "run", "-d", "--rm", "--name", name, "--network", network, "--network-alias", alias,
        BUSYBOX, "sh", "-c", f"mkdir /w && echo {text} > /w/index.html && httpd -f -p 80 -h /w",
    )  # fmt: skip


def fetch(network: str, url: str) -> str:
    """What a test container on `network` gets from `url` (empty if unreachable)."""
    return docker(
        "run", "--rm", "--network", network, BUSYBOX, "wget", "-q", "-T", "3", "-O", "-", url,
        check=False,
    )  # fmt: skip


@pytest.fixture
def world() -> Iterator[dict[str, str]]:
    if subprocess.run(["docker", "info"], capture_output=True, check=False).returncode != 0:
        pytest.skip("docker daemon not running")
    tag = uuid.uuid4().hex[:8]
    names = {"shared": f"pl-it-shared-{tag}", "mine": f"pl-it-mine-{tag}",
             "theirs": f"pl-it-theirs-{tag}", "outside": f"pl-it-outside-{tag}"}  # fmt: skip
    docker("pull", "-q", BUSYBOX)
    docker("network", "create", "--internal", names["shared"])
    serve(names["mine"], names["shared"], "acme-app", "acme")
    serve(names["theirs"], names["shared"], "globex-app", "globex")
    yield names
    for key in ("mine", "theirs", "outside"):
        docker("rm", "-f", names[key], check=False)
    docker("network", "rm", names["shared"], check=False)


async def test_a_run_reaches_its_own_target_and_no_other(world: dict[str, str]) -> None:
    networks = RunNetworks(shared_network=world["shared"])
    run_id = f"it-{uuid.uuid4().hex[:8]}"
    target = Target(name="acme", owner="Acme", base_url="http://acme-app:80")
    try:
        name = await networks.ensure(
            run_id=run_id, org_id="org_acme", target=target, registered=True
        )
        assert docker("network", "inspect", name, "--format", "{{.Internal}}") == "true"
        labels = docker("network", "inspect", name, "--format", "{{json .Labels}}")
        assert '"proofline.org":"org_acme"' in labels
        assert fetch(name, "http://acme-app/") == "acme"
        assert fetch(name, "http://globex-app/") == ""  # the other customer is not there
        assert fetch(name, "http://example.com/") == ""  # and there is no way out
    finally:
        await networks.remove(run_id)
    assert docker("network", "ls", "-q", "--filter", f"name={network_name(run_id)}") == ""
    assert "acme" in fetch(world["shared"], "http://acme-app/")  # the target itself is untouched


async def test_the_gateway_forwards_to_one_address_only(world: dict[str, str]) -> None:
    # Exists already after the first run: the error is ignored.
    docker("network", "create", "--label", "proofline.managed=true", EGRESS_NETWORK, check=False)
    serve(world["outside"], EGRESS_NETWORK, "outside", "customer")
    address = docker(
        "inspect", world["outside"], "--format",
        "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
    )  # fmt: skip

    async def resolve(host: str) -> list[str]:
        return [address]

    networks = RunNetworks(shared_network=world["shared"], resolve=resolve, allow_private=True)
    run_id = f"it-{uuid.uuid4().hex[:8]}"
    target = Target(name="shop", owner="Acme", base_url="http://shop.acme.test:80")
    try:
        name = await networks.ensure(
            run_id=run_id, org_id="org_acme", target=target, registered=False
        )
        assert fetch(name, "http://shop.acme.test/") == "customer"
        assert fetch(name, "http://acme-app/") == ""  # shared-network apps are not reachable
    finally:
        await networks.remove(run_id)
    assert docker("ps", "-aq", "--filter", f"name={gateway_name(run_id)}") == ""
