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
4. Evidence: every request the ``api`` client sends is recorded. When a test
   fails, its last exchanges (method, URL, status, body excerpts, secrets
   masked) are attached to the JUnit report as the ``proofline.http`` property,
   and the last read-only request is replayed once, outside the test's logic,
   to show whether the application really answers that way.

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
    from collections.abc import Callable, Generator, Iterator

    import httpx

ALLOWED_HOSTS_ENV = "PROOFLINE_ALLOWED_HOSTS"
VIOLATIONS_FILE_ENV = "PROOFLINE_VIOLATIONS_FILE"
BASE_URL_ENV = "TARGET_BASE_URL"
READ_ONLY_ENV = "PROOFLINE_READ_ONLY"
ACCESS_ENV = "PROOFLINE_ACCESS"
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


# -- evidence ------------------------------------------------------------------

HTTP_PROPERTY = "proofline.http"
MAX_BODY = 1500
MAX_EXCHANGES = 5
MAX_SCREEN = 3500
_SECRET_KEYS = ("password", "passwd", "secret", "token", "authorization", "api_key", "apikey")


def _mask(text: str) -> str:
    """Mask the values of JSON or form fields that look like secrets."""
    import re

    for key in _SECRET_KEYS:
        text = re.sub(rf'("[^"]*{key}[^"]*"\s*:\s*)"[^"]*"', r'\1"***"', text, flags=re.IGNORECASE)
        text = re.sub(rf"((?:^|&)[^=&]*{key}[^=&]*=)[^&]*", r"\1***", text, flags=re.IGNORECASE)
    return text


def _excerpt(data: bytes | str | None) -> str:
    if not data:
        return ""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    text = _mask(text)
    return text if len(text) <= MAX_BODY else text[:MAX_BODY] + " … [truncated]"


@dataclass
class Exchange:
    method: str
    url: str
    path: str
    kind: str = "api"  # "page": a browser test opened this address with page.goto
    request_body: str = ""
    status: int | None = None
    response_body: str = ""
    error: str = ""
    replay_status: int | None = None
    replay_body: str = ""
    replay_note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in ("", None)}


_EXCHANGES = pytest.StashKey[list[Exchange]]()
_RAW = pytest.StashKey[dict[int, Any]]()


def recorder(item: pytest.Item) -> dict[str, list[Callable[..., Any]]]:
    """httpx event hooks that keep the item's exchanges (and the raw last request)."""
    exchanges: list[Exchange] = item.stash.setdefault(_EXCHANGES, [])
    raw: dict[int, Any] = item.stash.setdefault(_RAW, {})

    def on_request(request: httpx.Request) -> None:
        exchanges.append(
            Exchange(
                method=request.method,
                url=str(request.url),
                path=request.url.path,
                request_body=_excerpt(request.content),
            )
        )
        raw[len(exchanges) - 1] = request

    def on_response(response: httpx.Response) -> None:
        response.read()
        for exchange in reversed(exchanges):
            if exchange.url == str(response.request.url) and exchange.status is None:
                exchange.status = response.status_code
                exchange.response_body = _excerpt(response.content)
                break

    return {"request": [on_request], "response": [on_response]}


def _replay(item: pytest.Item) -> None:
    """Send the last request again, once, if it cannot change data."""
    exchanges = item.stash.get(_EXCHANGES, [])
    raw = item.stash.get(_RAW, {})
    if not exchanges:
        return
    last = exchanges[-1]
    request = raw.get(len(exchanges) - 1)
    if last.method.upper() not in SAFE_METHODS:
        last.replay_note = "not replayed: it could change data"
        return
    if request is None:
        return
    import httpx

    try:
        with httpx.Client(timeout=10.0) as client:
            again = client.send(client.build_request(request.method, request.url,
                                                     headers=request.headers))  # fmt: skip
        last.replay_status = again.status_code
        last.replay_body = _excerpt(again.content)
    except httpx.HTTPError as exc:
        last.replay_note = f"replay failed: {type(exc).__name__}"


def _mask_fields(snapshot: str) -> str:
    """Mask what was typed into fields whose name looks like a secret."""
    import re

    names = "|".join((*_SECRET_KEYS, "api key"))
    return re.sub(rf'(textbox "[^"]*(?:{names})[^"]*"[^:\n]*:).*', r"\1 ***", snapshot,
                  flags=re.IGNORECASE)  # fmt: skip


def _screen(item: pytest.Item) -> None:
    """Add what the page showed when a browser test failed: its roles and texts, the
    same terms the test uses. Without it nobody can tell a wrong locator from a bug."""
    page = getattr(item, "funcargs", {}).get("page")
    exchanges: list[Exchange] = item.stash.get(_EXCHANGES, [])
    opened = next((e for e in reversed(exchanges) if e.kind == "page"), None)
    if page is None or opened is None:
        return
    try:
        shown = page.locator("body").aria_snapshot(timeout=2000)
        where = page.url
    except Exception:  # the page may be closed, or the browser gone
        return
    text = _mask_fields(shown)
    if len(text) > MAX_SCREEN:
        text = text[:MAX_SCREEN] + " … [truncated]"
    opened.response_body = f"# the page at {where[:200]} when the test failed\n{text}"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.when != "call" or not report.failed:
        return report
    exchanges = item.stash.get(_EXCHANGES, [])
    if exchanges:
        for exchange in exchanges:
            if exchange.status is None and not exchange.error:
                exchange.error = "no response"
        _screen(item)
        _replay(item)
        payload = json.dumps([e.as_dict() for e in exchanges[-MAX_EXCHANGES:]])
        # JUnit writes the properties of the teardown report, copied from the item.
        item.user_properties.append((HTTP_PROPERTY, payload))
    return report


@pytest.fixture(autouse=True)
def _record_pages(request: pytest.FixtureRequest) -> None:
    """Keep the addresses a browser test opens itself (``page.goto``) and what each
    answered. Links it clicks are the application's own and are not recorded."""
    if "page" not in request.fixturenames:
        return
    page = request.getfixturevalue("page")
    original = getattr(page, "goto", None)
    if original is None:
        return
    exchanges: list[Exchange] = request.node.stash.setdefault(_EXCHANGES, [])

    def goto(url: str, **kwargs: Any) -> Any:
        from urllib.parse import urlsplit

        response = original(url, **kwargs)
        if response is not None:
            exchanges.append(
                Exchange(
                    method="GET",
                    url=response.url,
                    path=urlsplit(url).path or "/",
                    kind="page",
                    status=response.status,
                )
            )
        return response

    page.goto = goto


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


WAKE_UP_S = 60.0


def wait_for_target(url: str, limit_s: float = WAKE_UP_S) -> bool:
    """Wait until the application answers anything at all. One that sleeps when idle
    takes a while to start, and the first tests would fail for that alone."""
    import httpx

    until = time.monotonic() + limit_s
    while True:
        try:
            httpx.get(url, timeout=min(10.0, max(1.0, limit_s)))
            return True
        except httpx.HTTPError:
            if time.monotonic() >= until:
                return False  # the tests say so themselves, each with its evidence
            time.sleep(1.0)


def pytest_collection_finish(session: pytest.Session) -> None:
    url = os.environ.get(BASE_URL_ENV)
    if url and session.items and not session.config.option.collectonly:
        wait_for_target(url)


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
def api(target_url: str, request: pytest.FixtureRequest) -> Iterator[httpx.Client]:
    import httpx

    hooks = recorder(request.node)
    if os.environ.get(READ_ONLY_ENV) == "1":
        hooks["request"].insert(0, read_only_hook())
    with httpx.Client(base_url=target_url, timeout=10.0, event_hooks=hooks) as client:
        yield client


# -- signed-in requests (the project's test access) ------------------------------------


def _dig(data: Any, path: str) -> Any:
    for part in path.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


def sign_in(access: dict[str, Any], target_url: str) -> str:
    """The header value after signing in with the project's test account."""
    import httpx

    with httpx.Client(base_url=target_url, timeout=10.0) as client:
        response = client.post(access["login_path"], json=json.loads(access["login_body"]))
    if response.status_code >= 400:
        pytest.fail(
            f"Proofline sandbox: signing in with the project's test access failed: "
            f"POST {access['login_path']} answered {response.status_code}",
            pytrace=False,
        )
    try:
        token = _dig(response.json(), access.get("token_field") or "access_token")
    except ValueError:
        token = None
    if not isinstance(token, str) or not token:
        pytest.fail(
            f"Proofline sandbox: the sign-in answer has no '{access.get('token_field')}' field",
            pytrace=False,
        )
    return f"{(access.get('scheme') or '').strip()} {token}".strip()


class _Session:
    """The test account's session, shared by a batch. An application that resets its
    data or expires sessions forgets it: a 401 signs in again and repeats the request
    once. A request that is refused with a fresh session too is refused for real."""

    def __init__(self, access: dict[str, Any], target_url: str) -> None:
        self.access, self.target_url = access, target_url
        self.name = access.get("header_name") or "Authorization"
        self.renews = access["mode"] != "header"
        self.value = sign_in(access, target_url) if self.renews else access["header_value"]

    def auth(self) -> httpx.Auth:
        import httpx

        session = self

        class SignedIn(httpx.Auth):
            def auth_flow(
                self, request: httpx.Request
            ) -> Generator[httpx.Request, httpx.Response, None]:
                request.headers[session.name] = session.value
                response = yield request
                if response.status_code == 401 and session.renews:
                    session.value = sign_in(session.access, session.target_url)
                    request.headers[session.name] = session.value
                    yield request

        return SignedIn()


@pytest.fixture(scope="session")
def _session(target_url: str) -> _Session:
    raw = os.environ.get(ACCESS_ENV)
    if not raw:
        pytest.skip("this project has no test access configured (Settings → the project)")
    return _Session(json.loads(raw), target_url)


@pytest.fixture
def auth_api(
    target_url: str, request: pytest.FixtureRequest, _session: _Session
) -> Iterator[httpx.Client]:
    """Like ``api``, signed in as the project's test account."""
    import httpx

    hooks = recorder(request.node)
    if os.environ.get(READ_ONLY_ENV) == "1":
        hooks["request"].insert(0, read_only_hook())
    with httpx.Client(
        base_url=target_url, timeout=10.0, event_hooks=hooks, auth=_session.auth()
    ) as client:
        yield client
