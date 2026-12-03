"""The reusable GitHub Action script against a fake Proofline API."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

RUN = {
    "id": "r1",
    "target": "shoplite",
    "state": "awaiting_approval",
    "cost_usd": 0.12,
    "summary": {"passed": 30, "failed": 2, "errors": 0},
}
REVIEW = {
    "bugs": [{"title": "Discount truncated", "severity": "major", "criterion_id": "AC-08.3"}],
    "needs_human": [],
}


class Api(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str, str]]] = []

    def _send(self, body: object, code: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self.seen.append(("POST", self.path, self.rfile.read(length).decode()))
        assert self.headers["Authorization"] == "Bearer tok"
        self._send({**RUN, "state": "queued"}, 201)

    def do_GET(self) -> None:
        self.seen.append(("GET", self.path, ""))
        self._send(REVIEW if self.path.endswith("/review") else RUN)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def api() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_action_starts_waits_and_summarises(api: str, repo_root: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.txt"
    env = {
        "PROOFLINE_API_URL": api,
        "PROOFLINE_API_TOKEN": "tok",
        "PROOFLINE_TARGET": "shoplite",
        "PROOFLINE_MAX_USD": "0.5",
        "GITHUB_OUTPUT": str(out),
        "PATH": "/usr/bin:/bin",
    }
    done = subprocess.run(
        [sys.executable, str(repo_root / "action" / "run.py")],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "### Proofline run `r1`: **awaiting_approval**" in done.stdout
    assert "Discount truncated (major, AC-08.3)" in done.stdout
    assert f"[Review and approve]({api}/review/r1)" in done.stdout
    outputs = out.read_text()
    assert "run-id=r1" in outputs
    assert "state=awaiting_approval" in outputs
    assert "bug-reports=1" in outputs
    created = next(s for s in Api.seen if s[0] == "POST")
    assert json.loads(created[2]) == {"target": "shoplite", "max_usd": 0.5}


def test_action_refuses_non_http_urls(repo_root: Path) -> None:
    env = {
        "PROOFLINE_API_URL": "file:///etc/passwd",
        "PROOFLINE_API_TOKEN": "t",
        "PROOFLINE_TARGET": "x",
        "PATH": "/usr/bin:/bin",
    }
    done = subprocess.run(
        [sys.executable, str(repo_root / "action" / "run.py")],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode != 0
    assert "http(s)" in done.stderr + done.stdout
