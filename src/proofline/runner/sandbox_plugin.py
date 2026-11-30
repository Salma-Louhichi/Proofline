"""pytest plugin loaded inside the sandboxed runner (``-p proofline_sandbox``).

It does two jobs:

1. Network guard (defence in depth). Every DNS lookup and socket connection made
   by the test process is checked against ``PROOFLINE_ALLOWED_HOSTS``. Anything
   else raises :class:`NetworkPolicyViolation` and is logged to
   ``PROOFLINE_VIOLATIONS_FILE``. The primary control is the container's
   internal Docker network; this guard turns a silent timeout into a clear,
   attributable failure and also covers local runs outside Docker.
2. Fixtures for generated tests: ``target_url`` and ``api`` (an ``httpx.Client``).
   When ``PROOFLINE_READ_ONLY=1`` the client refuses state-changing methods.
3. Browser tests: pytest-playwright's ``page`` gets ``TARGET_BASE_URL`` as its
   base URL, so tests use relative paths (``page.goto("/cart")``). On read-only
   targets browser tests are skipped, since a browser can submit forms.

This module must stay standalone (stdlib + pytest, httpx imported lazily): it is
copied into the runner image without the rest of Proofline.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import httpx

ALLOWED_HOSTS_ENV = "PROOFLINE_ALLOWED_HOSTS"
VIOLATIONS_FILE_ENV = "PROOFLINE_VIOLATIONS_FILE"
BASE_URL_ENV = "TARGET_BASE_URL"
READ_ONLY_ENV = "PROOFLINE_READ_ONLY"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


class NetworkPolicyViolation(ConnectionRefusedError):
    """Raised when test code tries to reach a host outside the allowlist."""


class ReadOnlyTargetViolation(RuntimeError):
    """Raised when a test sends a state-changing request to a read-only target."""


@dataclass(frozen=True)
class AllowedHost:
    host: str
    port: int | None  # None means any port

    def matches(self, host: str, port: int | None) -> bool:
        host_ok = host.lower().rstrip(".") == self.host
        return host_ok and (self.port is None or port is None or self.port == port)


def parse_allowlist(raw: str) -> tuple[AllowedHost, ...]:
    """Parse ``"shoplite:8000, 10.0.0.5"`` into entries. Ports are optional."""
    entries: list[AllowedHost] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if item.startswith("["):  # [::1]:8000
            host, _, rest = item[1:].partition("]")
            port = int(rest.removeprefix(":")) if rest.startswith(":") else None
        elif item.count(":") == 1:
            host, port_text = item.split(":")
            port = int(port_text)
        else:
            host, port = item, None
        entries.append(AllowedHost(host.lower().rstrip("."), port))
    return tuple(entries)


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


@dataclass
class NetworkGuard:
    allowed: tuple[AllowedHost, ...]
    violations_file: Path | None = None
    _allowed_ips: set[tuple[str, int | None]] = field(default_factory=set)
    _originals: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> NetworkGuard:
        file = os.environ.get(VIOLATIONS_FILE_ENV)
        return cls(
            allowed=parse_allowlist(os.environ.get(ALLOWED_HOSTS_ENV, "")),
            violations_file=Path(file) if file else None,
        )

    def permits(self, host: str, port: int | None) -> bool:
        if any(entry.matches(host, port) for entry in self.allowed):
            return True
        return (host, port) in self._allowed_ips or (host, None) in self._allowed_ips

    def _record(self, kind: str, host: str, port: int | None) -> None:
        if self.violations_file is None:
            return
        line = json.dumps({"ts": time.time(), "kind": kind, "host": host, "port": port})
        try:
            with self.violations_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass  # logging must never mask the violation itself

    def _deny(self, kind: str, host: str, port: int | None) -> NetworkPolicyViolation:
        self._record(kind, host, port)
        target = f"{host}:{port}" if port is not None else host
        return NetworkPolicyViolation(
            f"Proofline sandbox: connection to {target} is not allowed "
            f"(allowed: {', '.join(self._describe()) or 'nothing'})"
        )

    def _describe(self) -> list[str]:
        return [e.host if e.port is None else f"{e.host}:{e.port}" for e in self.allowed]

    def install(self) -> None:
        if self._originals:
            return
        original_getaddrinfo = socket.getaddrinfo
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex

        # Resolve allowed host names once, so connections by IP are recognised.
        for entry in self.allowed:
            if _is_ip(entry.host):
                self._allowed_ips.add((entry.host, entry.port))
                continue
            try:
                infos = original_getaddrinfo(entry.host, entry.port, proto=socket.IPPROTO_TCP)
            except OSError:
                continue
            for info in infos:
                self._allowed_ips.add((str(info[4][0]), entry.port))

        guard = self

        def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            name = host.decode() if isinstance(host, bytes) else str(host)
            port_num = int(port) if isinstance(port, int | str) and str(port).isdigit() else None
            if not guard.permits(name, port_num):
                raise guard._deny("dns", name, port_num)
            return original_getaddrinfo(host, port, *args, **kwargs)

        def check(address: Any) -> None:
            if isinstance(address, tuple) and len(address) >= 2:
                host, port = str(address[0]), int(address[1])
                if not guard.permits(host, port):
                    raise guard._deny("connect", host, port)

        def connect(self: socket.socket, address: Any) -> None:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                check(address)
            original_connect(self, address)

        def connect_ex(self: socket.socket, address: Any) -> int:
            if self.family in (socket.AF_INET, socket.AF_INET6):
                check(address)
            return original_connect_ex(self, address)

        self._originals = {
            "getaddrinfo": original_getaddrinfo,
            "connect": original_connect,
            "connect_ex": original_connect_ex,
        }
        socket.getaddrinfo = getaddrinfo
        socket.socket.connect = connect  # type: ignore[method-assign,assignment]
        socket.socket.connect_ex = connect_ex  # type: ignore[method-assign,assignment]

    def uninstall(self) -> None:
        if not self._originals:
            return
        socket.getaddrinfo = self._originals["getaddrinfo"]
        socket.socket.connect = self._originals["connect"]  # type: ignore[method-assign]
        socket.socket.connect_ex = self._originals["connect_ex"]  # type: ignore[method-assign]
        self._originals = {}


@contextmanager
def guarded(allowlist: str, violations_file: Path | None = None) -> Iterator[NetworkGuard]:
    """Install a guard for the duration of a ``with`` block (used by unit tests)."""
    guard = NetworkGuard(parse_allowlist(allowlist), violations_file)
    guard.install()
    try:
        yield guard
    finally:
        guard.uninstall()


def read_only_hook() -> Callable[[httpx.Request], None]:
    def hook(request: httpx.Request) -> None:
        if request.method.upper() not in SAFE_METHODS:
            raise ReadOnlyTargetViolation(
                f"Proofline sandbox: {request.method} {request.url} refused, "
                "the target is not registered as a test environment"
            )

    return hook


# -- pytest hooks and fixtures -------------------------------------------------

_GUARD_KEY = pytest.StashKey[NetworkGuard]()


def pytest_configure(config: pytest.Config) -> None:
    url = os.environ.get(BASE_URL_ENV)
    if url and hasattr(config.option, "base_url") and not config.option.base_url:
        config.option.base_url = url.rstrip("/")
    if ALLOWED_HOSTS_ENV in os.environ:
        guard = NetworkGuard.from_env()
        guard.install()
        config.stash[_GUARD_KEY] = guard


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if os.environ.get(READ_ONLY_ENV) != "1":
        return
    skip = pytest.mark.skip(reason="browser tests need a target marked test_env: true")
    for item in items:
        if "page" in getattr(item, "fixturenames", ()):
            item.add_marker(skip)


def pytest_unconfigure(config: pytest.Config) -> None:
    guard = config.stash.get(_GUARD_KEY, None)
    if guard is not None:
        guard.uninstall()


@pytest.fixture(scope="session")
def target_url() -> str:
    url = os.environ.get(BASE_URL_ENV)
    if not url:
        pytest.fail(f"{BASE_URL_ENV} is not set", pytrace=False)
    return url.rstrip("/")


@pytest.fixture
def api(target_url: str) -> Iterator[httpx.Client]:
    import httpx

    hooks: dict[str, list[Callable[..., Any]]] = {"request": []}
    if os.environ.get(READ_ONLY_ENV) == "1":
        hooks["request"].append(read_only_hook())
    with httpx.Client(base_url=target_url, timeout=10.0, event_hooks=hooks) as client:
        yield client
