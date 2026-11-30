from __future__ import annotations

import json
import socket
import tempfile
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from proofline.runner import sandbox_plugin as sp


class _Hello(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"hello")

    do_POST = do_GET  # noqa: N815

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[int]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Hello)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1]
    httpd.shutdown()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("shoplite:8000", [sp.AllowedHost("shoplite", 8000)]),
        (
            " A.example.  , 10.0.0.5 ",
            [sp.AllowedHost("a.example", None), sp.AllowedHost("10.0.0.5", None)],
        ),
        ("[::1]:8000", [sp.AllowedHost("::1", 8000)]),
        ("", []),
    ],
)
def test_parse_allowlist(raw: str, expected: list[sp.AllowedHost]) -> None:
    assert list(sp.parse_allowlist(raw)) == expected


def test_entry_matching_respects_port() -> None:
    entry = sp.AllowedHost("shoplite", 8000)
    assert entry.matches("SHOPLITE", 8000)
    assert not entry.matches("shoplite", 9000)
    assert not entry.matches("evil.example", 8000)
    assert sp.AllowedHost("shoplite", None).matches("shoplite", 1234)


def test_allowed_host_is_reachable(server: int) -> None:
    with sp.guarded(f"127.0.0.1:{server}"):
        assert httpx.get(f"http://127.0.0.1:{server}/").text == "hello"


def test_hostname_resolves_to_allowed_ip(server: int) -> None:
    with sp.guarded(f"localhost:{server}"):
        assert httpx.get(f"http://localhost:{server}/").status_code == 200


def test_other_port_on_same_host_is_blocked(server: int, tmp_path: Path) -> None:
    log = tmp_path / "violations.jsonl"
    with sp.guarded("127.0.0.1:1", log), pytest.raises(httpx.ConnectError, match="not allowed"):
        httpx.get(f"http://127.0.0.1:{server}/")
    record = json.loads(log.read_text().splitlines()[0])
    assert record["host"] == "127.0.0.1"
    assert record["port"] == server
    assert record["kind"] in {"dns", "connect"}  # httpx resolves IP literals too


def test_dns_lookup_of_other_host_is_blocked_before_any_packet(tmp_path: Path) -> None:
    log = tmp_path / "v.jsonl"
    with sp.guarded("shoplite:8000", log), pytest.raises(sp.NetworkPolicyViolation):
        socket.getaddrinfo("example.com", 443)
    assert json.loads(log.read_text())["kind"] == "dns"


def test_raw_socket_connect_ex_is_blocked() -> None:
    with (
        sp.guarded("shoplite:8000"),
        socket.socket() as s,
        pytest.raises(sp.NetworkPolicyViolation),
    ):
        s.connect_ex(("1.1.1.1", 53))


def test_empty_allowlist_blocks_everything(server: int) -> None:
    with sp.guarded(""), pytest.raises(httpx.ConnectError, match="allowed: nothing"):
        httpx.get(f"http://127.0.0.1:{server}/")


def test_uninstall_restores_socket_functions() -> None:
    original = (socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex)
    guard = sp.NetworkGuard(sp.parse_allowlist("x:1"))
    guard.install()
    guard.install()  # idempotent
    assert socket.getaddrinfo is not original[0]
    guard.uninstall()
    guard.uninstall()
    assert (socket.getaddrinfo, socket.socket.connect, socket.socket.connect_ex) == original


def test_unix_sockets_are_not_restricted() -> None:
    # macOS limits AF_UNIX paths to ~104 bytes, so pytest's tmp_path is too long.
    folder = tempfile.mkdtemp(prefix="pl-", dir="/tmp")
    path = f"{folder}/s.sock"
    with socket.socket(socket.AF_UNIX) as srv:
        srv.bind(path)
        srv.listen()
        with sp.guarded(""), socket.socket(socket.AF_UNIX) as client:
            client.connect(path)


def test_violation_logging_never_masks_the_error(tmp_path: Path) -> None:
    unwritable = tmp_path / "missing-dir" / "v.jsonl"
    with sp.guarded("", unwritable), pytest.raises(sp.NetworkPolicyViolation):
        socket.getaddrinfo("example.com", 80)


def test_read_only_hook_allows_safe_methods_only() -> None:
    hook = sp.read_only_hook()
    hook(httpx.Request("GET", "http://t/"))
    with pytest.raises(sp.ReadOnlyTargetViolation, match="DELETE"):
        hook(httpx.Request("DELETE", "http://t/x"))


# -- the plugin inside a real pytest process ------------------------------------

GENERATED_TEST = """
import httpx

def test_target(api, target_url):
    assert target_url.startswith("http://127.0.0.1")
    assert api.get("/").text == "hello"

def test_escape():
    httpx.get("http://example.com", timeout=2)
"""


def test_plugin_end_to_end(pytester: pytest.Pytester, server: int, tmp_path: Path) -> None:
    pytester.makepyfile(test_generated=GENERATED_TEST)
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{server}/")
    pytester._monkeypatch.setenv(sp.ALLOWED_HOSTS_ENV, f"127.0.0.1:{server}")
    pytester._monkeypatch.setenv(sp.VIOLATIONS_FILE_ENV, str(tmp_path / "v.jsonl"))
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*connection to example.com*not allowed*"])
    assert (tmp_path / "v.jsonl").read_text().count("example.com") == 1


def test_plugin_read_only_mode(pytester: pytest.Pytester, server: int) -> None:
    pytester.makepyfile(
        test_writes="def test_post(api):\n    api.post('/orders')\n"
        "def test_get(api):\n    api.get('/')\n"
    )
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{server}")
    pytester._monkeypatch.setenv(sp.READ_ONLY_ENV, "1")
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*POST*refused*not registered as a test environment*"])


def test_missing_target_url_fails_clearly(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_x="def test_x(target_url):\n    pass\n")
    pytester._monkeypatch.delenv(sp.BASE_URL_ENV, raising=False)
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin")
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*TARGET_BASE_URL is not set*"])


def test_browser_tests_are_skipped_on_read_only_targets(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_ui="""
import pytest

@pytest.fixture
def page():
    return object()

def test_ui(page):
    pass

def test_api():
    pass
"""
    )
    pytester._monkeypatch.setenv(sp.READ_ONLY_ENV, "1")
    result = pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin", "-rs")
    result.assert_outcomes(passed=1, skipped=1)
    result.stdout.fnmatch_lines(["*browser tests need a target marked test_env: true*"])
