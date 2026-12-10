"""The reusable GitHub Action script against a fake Proofline API that also plays
GitHub's: the check result, the single updated comment, and the job summary."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

RUN = {
    "id": "r1",
    "target": "checkout",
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
    comments: ClassVar[list[dict[str, Any]]] = []
    run: ClassVar[dict[str, Any]] = RUN
    review: ClassVar[dict[str, Any]] = REVIEW

    def _send(self, body: object, code: int = 200) -> None:
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> str:
        return self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()

    def do_POST(self) -> None:
        body = self._body()
        self.seen.append(("POST", self.path, body))
        if self.path.startswith("/repos/"):
            assert self.headers["Authorization"] == "Bearer gh"
            self.comments.append({"id": len(self.comments) + 1, **json.loads(body)})
            self._send({}, 201)
            return
        assert self.headers["Authorization"] == "Bearer pl_key"
        self._send({**self.run, "state": "queued"}, 201)

    def do_PATCH(self) -> None:
        body = json.loads(self._body())
        comment_id = int(self.path.rsplit("/", 1)[1])
        self.seen.append(("PATCH", self.path, ""))
        for comment in self.comments:
            if comment["id"] == comment_id:
                comment["body"] = body["body"]
        self._send({})

    def do_GET(self) -> None:
        self.seen.append(("GET", self.path, ""))
        if self.path.startswith("/repos/"):
            self._send(self.comments)
        else:
            self._send(self.review if self.path.endswith("/review") else self.run)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def api() -> Iterator[str]:
    Api.seen, Api.comments, Api.run, Api.review = [], [], RUN, REVIEW
    server = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _action(
    repo_root: Path, tmp_path: Path, api: str, **more: str
) -> subprocess.CompletedProcess[str]:
    env = {
        "PROOFLINE_API_URL": api,
        "PROOFLINE_API_KEY": "pl_key",
        "PROOFLINE_PROJECT": "checkout",
        "GITHUB_OUTPUT": str(tmp_path / "out.txt"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        "GITHUB_API_URL": api,
        "GITHUB_REPOSITORY": "acme/shop",
        "GITHUB_TOKEN": "gh",
        "PR_NUMBER": "7",
        "PROOFLINE_POLL_SECONDS": "0",
        "PATH": "/usr/bin:/bin",
        **more,
    }
    return subprocess.run(
        [sys.executable, str(repo_root / "action" / "run.py")],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip


def test_bugs_fail_the_check_and_one_comment_is_kept_up_to_date(
    api: str, repo_root: Path, tmp_path: Path
) -> None:
    done = _action(repo_root, tmp_path, api)
    assert done.returncode == 1  # bug reports wait for a decision: a red check
    created = next(s for s in Api.seen if s[0] == "POST" and s[1] == "/api/runs")
    assert json.loads(created[2]) == {"project": "checkout"}
    assert "❌ Proofline: 1 bug report(s) and 0 failure(s) wait" in done.stdout
    assert "| Discount truncated | major | AC-08.3 |" in done.stdout
    assert f"[Review and approve]({api}/review/r1)" in done.stdout
    assert "Discount truncated" in (tmp_path / "summary.md").read_text()
    outputs = (tmp_path / "out.txt").read_text()
    assert "run-id=r1" in outputs
    assert "bug-reports=1" in outputs
    assert "passed=false" in outputs
    assert len(Api.comments) == 1

    Api.run, Api.review = {**RUN, "state": "completed"}, {"bugs": [], "needs_human": []}
    again = _action(repo_root, tmp_path, api)
    assert again.returncode == 0
    assert len(Api.comments) == 1  # edited, not a second comment
    assert "✅ Proofline: No product bug found" in Api.comments[0]["body"]
    assert any(s[0] == "PATCH" for s in Api.seen)


@pytest.mark.parametrize(
    ("fail_on", "state", "code"),
    [
        ("errors", "awaiting_approval", 0),  # bugs found, but only errors fail the check
        ("errors", "failed", 1),
        ("never", "failed", 0),
        ("bugs", "stopped", 1),
    ],
)
def test_fail_on_decides_what_turns_the_check_red(
    api: str, repo_root: Path, tmp_path: Path, fail_on: str, state: str, code: int
) -> None:
    Api.run = {**RUN, "state": state, "stop_reason": "budget cap"}
    done = _action(repo_root, tmp_path, api, PROOFLINE_FAIL_ON=fail_on)
    assert done.returncode == code, done.stdout + done.stderr


def test_without_a_pull_request_it_only_writes_the_summary(
    api: str, repo_root: Path, tmp_path: Path
) -> None:
    done = _action(repo_root, tmp_path, api, PR_NUMBER="", PROOFLINE_FAIL_ON="never")
    assert done.returncode == 0
    assert Api.comments == []
    assert (tmp_path / "summary.md").exists()


def test_action_refuses_non_http_urls_and_missing_inputs(repo_root: Path, tmp_path: Path) -> None:
    bad = _action(repo_root, tmp_path, "file:///etc/passwd")
    assert bad.returncode != 0
    assert "http(s)" in bad.stderr + bad.stdout
    nothing = _action(repo_root, tmp_path, "http://127.0.0.1:9", PROOFLINE_PROJECT="")
    assert nothing.returncode != 0
    assert "give project" in nothing.stderr + nothing.stdout


def test_known_bugs_keep_the_check_red(api: str, repo_root: Path, tmp_path: Path) -> None:
    Api.run = {**RUN, "state": "completed"}
    Api.review = {"bugs": [], "needs_human": [], "known": [{"summary": "total wrong (#3)"}]}
    done = _action(repo_root, tmp_path, api)
    assert done.returncode == 1
    assert "1 already reported bug(s) still fail" in done.stdout
    assert "No product bug found" not in done.stdout
    assert "Still failing: total wrong (#3)" in done.stdout
