from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from proofline.approvals import (
    ApprovalClaims,
    ApprovalError,
    content_hash,
    generate_keypair,
    issue_content,
    pr_content,
    sign,
    verify,
)
from proofline.mcp_client import ToolCallError, call_tool
from proofline.mcp_servers import tracker
from proofline.runner.models import Outcome
from proofline.triage.rules import from_message, from_reruns

PRIVATE, PUBLIC = generate_keypair()


def token(
    kind: str = "issue",
    item: str = "1",
    content: str = "t\n\nb",
    run: str = "r1",
    at: datetime | None = None,
    private: str = PRIVATE,
) -> str:
    claims = ApprovalClaims(
        run_id=run,
        kind=kind,
        item_id=item,
        content_sha256=content_hash(content),
        approver="salma",
        approved_at=at or datetime.now(UTC),
    )
    return sign(private, claims)


def test_valid_token_verifies() -> None:
    claims = verify(PUBLIC, token(), run_id="r1", kind="issue", item_id="1", content="t\n\nb")
    assert claims.approver == "salma"


@pytest.mark.parametrize(
    ("tok", "kwargs", "error"),
    [
        (token(content="other"), {}, "content changed"),
        (token(item="2"), {}, "different item"),
        (token(run="r2"), {}, "different item"),
        (token(kind="test_pr"), {}, "different item"),
        (token(at=datetime.now(UTC) - timedelta(days=8)), {}, "expired"),
        (token(private=generate_keypair()[0]), {}, "invalid"),
        ("garbage", {}, "invalid"),
        (token() + "x", {}, "invalid"),
    ],
)
def test_bad_tokens_are_refused(tok: str, kwargs: dict[str, str], error: str) -> None:
    with pytest.raises(ApprovalError, match=error):
        verify(PUBLIC, tok, run_id="r1", kind="issue", item_id="1", content="t\n\nb")


def test_content_helpers_are_canonical() -> None:
    assert issue_content("T", "B") == "T\n\nB"
    assert pr_content({"b": "2", "a": "1"}) == pr_content({"a": "1", "b": "2"})


def test_rules() -> None:
    assert from_reruns([Outcome.FAILED, Outcome.PASSED, Outcome.FAILED]).kind == "flaky"  # type: ignore[union-attr]
    assert from_reruns([Outcome.FAILED] * 3) is None
    policy = from_message(
        "ConnectError: Proofline sandbox: connection to evil.com:443 is not allowed (allowed: x)"
    )
    assert policy is not None
    assert policy.kind == "test_bug"
    env = from_message("httpx.ConnectError: [Errno 111] Connection refused")
    assert env is not None
    assert env.kind == "environment"
    assert from_message("AssertionError: assert 199 == 200") is None


# -- tracker-mcp ---------------------------------------------------------------------


async def test_local_tracker_files_only_approved_content(tmp_path: Path) -> None:
    server = tracker.build_server(
        run_id="r1", public_key=PUBLIC, backend=tracker.LocalBackend(tmp_path), labels=["proofline"]
    )
    args = {"item_id": "1", "title": "t", "body": "b"}
    url = await call_tool(server, "draft_issue", {**args, "approval_token": token()})
    assert Path(url.removeprefix("file://")).read_text().startswith("# t")
    with pytest.raises(ToolCallError, match="refused: content changed"):
        await call_tool(
            server, "draft_issue", {**args, "body": "edited", "approval_token": token()}
        )
    with pytest.raises(ToolCallError, match="refused"):
        await call_tool(server, "draft_issue", {**args, "approval_token": "forged"})
    files = {"us08/test_a.py": "x = 1\n"}
    pr = await call_tool(
        server,
        "open_test_pr",
        {
            "item_id": "suite",
            "title": "T",
            "body": "B",
            "files": files,
            "approval_token": token("test_pr", "suite", pr_content(files)),
        },
    )
    assert pr.endswith("PR.md")
    assert (tmp_path / "pull-request" / "files" / "us08" / "test_a.py").read_text() == "x = 1\n"


async def test_local_tracker_refuses_paths_outside_the_pr_folder(tmp_path: Path) -> None:
    server = tracker.build_server(
        run_id="r1", public_key=PUBLIC, backend=tracker.LocalBackend(tmp_path), labels=[]
    )
    files = {"../escape.py": "x"}
    with pytest.raises(ToolCallError, match="illegal path"):
        await call_tool(
            server,
            "open_test_pr",
            {
                "item_id": "suite",
                "title": "T",
                "body": "B",
                "files": files,
                "approval_token": token("test_pr", "suite", pr_content(files)),
            },
        )


async def test_github_backend_calls(tmp_path: Path) -> None:
    calls: list[tuple[str, str, dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        calls.append((request.method, request.url.path, body))
        path = request.url.path
        if path.endswith("/issues"):
            return httpx.Response(201, json={"html_url": "https://github.com/o/r/issues/7"})
        if path == "/repos/o/r":
            return httpx.Response(200, json={"default_branch": "main"})
        if path.endswith("/git/ref/heads/main"):
            return httpx.Response(200, json={"object": {"sha": "abc"}})
        if path.endswith("/pulls"):
            return httpx.Response(201, json={"html_url": "https://github.com/o/r/pull/8"})
        return httpx.Response(201, json={})

    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler)
    )
    backend = tracker.GitHubBackend("o/r", "tok", "tests/proofline", client=client)
    assert await backend.file_issue("T", "B", ["bug"]) == "https://github.com/o/r/issues/7"
    url = await backend.open_pr("proofline/r1", "T", "B", {"us08/test_a.py": "x"})
    assert url == "https://github.com/o/r/pull/8"
    methods = [(m, p) for m, p, _ in calls]
    assert ("POST", "/repos/o/r/git/refs") in methods
    assert ("PUT", "/repos/o/r/contents/tests/proofline/us08/test_a.py") in methods
    assert calls[-1][2] == {"title": "T", "head": "proofline/r1", "base": "main", "body": "B"}


async def test_github_errors_surface_as_tool_errors() -> None:
    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(lambda r: httpx.Response(403, text="nope")),
    )
    backend = tracker.GitHubBackend("o/r", "tok", "tests", client=client)
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="403"):
        await backend.file_issue("T", "B", [])


def test_tracker_gets_the_github_token_but_runner_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from proofline.mcp_client import stdio_server

    monkeypatch.setenv("PROOFLINE_TRACKER_GITHUB_TOKEN", "ghp_secret")
    runner = stdio_server("proofline.mcp_servers.runner", {}, tmp_path)
    tracker_params = stdio_server(
        "proofline.mcp_servers.tracker", {}, tmp_path, inherit_prefixes=("PROOFLINE_TRACKER_",)
    )
    assert "PROOFLINE_TRACKER_GITHUB_TOKEN" not in (runner.env or {})
    assert (tracker_params.env or {})["PROOFLINE_TRACKER_GITHUB_TOKEN"] == "ghp_secret"


def test_pem_keys_from_terraform_work_too() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    private_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    tok = token(private=private_pem)
    assert verify(public_pem, tok, run_id="r1", kind="issue", item_id="1", content="t\n\nb")
    with pytest.raises(ApprovalError):
        verify(PUBLIC, tok, run_id="r1", kind="issue", item_id="1", content="t\n\nb")
