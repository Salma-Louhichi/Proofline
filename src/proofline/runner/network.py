"""One sandbox network per run, so no run can reach another customer's application.

Each run gets its own ``internal`` Docker network (no route out), labelled with
its organization and run. The test containers and the browser of that run join
it, and so does exactly one way to the application under test:

* a registered target that is a container on the shared sandbox network (the
  local demo app, benchmark variants) is connected to the run's network under
  its host name;
* anything else (a customer's application on the internet) is reached through a
  small gateway container that answers to the application's host name on the
  run's network and forwards TCP to one address and port, resolved and checked
  here first. TLS passes through untouched: the tests still talk to the real
  host, certificate included.

Nothing else is on the network: not another run's containers, not another
customer's application, not the database. The network and the gateway are
removed when the run stops or waits for a human, and by the worker's reaper
after a crash.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from proofline.guardrails import PolicyViolation
from proofline.runner.sandbox import container_name

if TYPE_CHECKING:
    from proofline.guardrails.targets import Target

EGRESS_NETWORK = "proofline-egress"
GATEWAY_IMAGE = (
    "alpine/socat:1.8.0.3@sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e"
)

Docker = Callable[..., Awaitable[tuple[int, str]]]
Resolve = Callable[[str], Awaitable[list[str]]]


def network_name(run_id: str) -> str:
    return f"proofline-run-{run_id}"


def gateway_name(run_id: str) -> str:
    # Starts with the run's container name, so reap_containers removes it too.
    return f"{container_name(run_id)}-gateway"


def docker_cli(binary: str = "docker") -> Docker:
    async def run(*args: str) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            binary, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        out, _ = await proc.communicate()
        return proc.returncode or 0, out.decode(errors="replace")

    return run


async def _resolve(host: str) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return [str(info[4][0]) for info in infos]


def _is_private(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    return not ip.is_global or ip.is_multicast


def gateway_command(
    *, run_id: str, org_id: str, address: str, port: int, image: str = GATEWAY_IMAGE
) -> list[str]:
    """``docker run`` for the forwarder: unprivileged, read-only, tiny. Pure, so tested."""
    upstream = f"TCP6:[{address}]:{port}" if ":" in address else f"TCP4:{address}:{port}"
    return [
        "run", "-d", "--rm",
        "--name", gateway_name(run_id),
        "--label", "proofline.run=true",
        "--label", f"proofline.run_id={run_id}",
        "--label", f"proofline.org={org_id}",
        "--network", EGRESS_NETWORK,
        "--user", "65534:65534",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--sysctl", "net.ipv4.ip_unprivileged_port_start=0",
        "--memory", "64m",
        "--pids-limit", "128",
        image,
        f"TCP-LISTEN:{port},fork,reuseaddr", upstream,
    ]  # fmt: skip


@dataclass
class RunNetworks:
    """Creates and removes runs' networks through the Docker CLI (injectable for tests)."""

    shared_network: str = "proofline-sandbox"
    gateway_image: str = GATEWAY_IMAGE
    allow_private: bool = False
    docker: Docker = field(default_factory=docker_cli)
    resolve: Resolve = _resolve

    async def _ok(self, *args: str) -> str:
        code, out = await self.docker(*args)
        if code != 0:
            raise RuntimeError(f"docker {' '.join(args[:3])} failed: {out.strip()[:300]}")
        return out

    async def ensure(self, *, run_id: str, org_id: str, target: Target, registered: bool) -> str:
        """The run's network, created with its one route to the target. Idempotent."""
        name = network_name(run_id)
        if (await self.docker("network", "inspect", name))[0] == 0:
            return name
        await self._ok(
            "network", "create", "--internal",
            "--label", "proofline.run=true",
            "--label", f"proofline.run_id={run_id}",
            "--label", f"proofline.org={org_id}",
            name,
        )  # fmt: skip
        try:
            if not (registered and await self._connect_container(name, target.host)):
                await self._gateway(name, run_id, org_id, target, registered=registered)
        except BaseException:
            await self.remove(run_id)
            raise
        return name

    async def _connect_container(self, network: str, host: str) -> bool:
        """Connect the container that answers to `host` on the shared network, if any."""
        code, out = await self.docker("ps", "-q", "--filter", f"network={self.shared_network}")
        ids = out.split() if code == 0 else []
        if not ids:
            return False
        for container in json.loads(await self._ok("inspect", *ids)):
            endpoint = container["NetworkSettings"]["Networks"].get(self.shared_network) or {}
            names = {
                container["Name"].lstrip("/"),
                *(endpoint.get("Aliases") or []),
                *(endpoint.get("DNSNames") or []),
            }
            if host in names:
                await self._ok("network", "connect", "--alias", host, network, container["Id"])
                return True
        return False

    async def _gateway(
        self, network: str, run_id: str, org_id: str, target: Target, *, registered: bool
    ) -> None:
        host = target.host.strip("[]")
        try:
            addresses = [str(ipaddress.ip_address(host))]
        except ValueError:
            addresses = await self.resolve(host)
        if not addresses:
            raise PolicyViolation(f"{host} does not resolve")
        address = addresses[0]
        # A customer's project must stay on the internet, even if its DNS changed
        # since it was verified; registered targets are the operator's choice.
        if not registered and not self.allow_private and _is_private(address):
            raise PolicyViolation(f"{host} now resolves to a private address ({address})")
        if (await self.docker("network", "inspect", EGRESS_NETWORK))[0] != 0:
            await self.docker("network", "create", "--label", "proofline.managed=true",
                              EGRESS_NETWORK)  # fmt: skip
        await self.docker("rm", "-f", gateway_name(run_id))
        await self._ok(
            *gateway_command(
                run_id=run_id,
                org_id=org_id,
                address=address,
                port=target.port,
                image=self.gateway_image,
            )
        )
        await self._ok("network", "connect", "--alias", target.host, network, gateway_name(run_id))

    async def remove(self, run_id: str) -> None:
        """Remove the gateway, detach whatever is left, delete the network. Never raises."""
        name = network_name(run_id)
        await self.docker("rm", "-f", gateway_name(run_id))
        attached = "{{range $id, $c := .Containers}}{{$id}} {{end}}"
        code, out = await self.docker("network", "inspect", name, "--format", attached)
        if code != 0:
            return
        for container in out.split():
            await self.docker("network", "disconnect", "-f", name, container)
        await self.docker("network", "rm", name)
