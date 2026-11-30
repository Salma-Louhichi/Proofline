"""tracker-mcp: file issues and open test pull requests, only with a signed approval.

Every call carries an approval token signed by the review UI. The server checks
it against the run, the item and a hash of the exact content (ADR-009); without
it nothing is published. Two backends:

- ``local``: writes Markdown issues and the test files under an output folder
  (the benchmark, demos, tests).
- ``github``: GitHub REST API; issues in ``repo``, tests on a branch and a PR.

Run as ``python -m proofline.mcp_servers.tracker`` with PROOFLINE_MCP_* and
PROOFLINE_TRACKER_* variables; only this process receives the GitHub token.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
from pathlib import Path
from typing import Literal, Protocol

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from proofline.approvals import ApprovalError, issue_content, pr_content, verify
from proofline.guardrails.paths import WriteScopeError, resolve_in_scope
from proofline.guardrails.targets import TrackerConfig

_SAFE = re.compile(r"[^a-z0-9]+")


class Backend(Protocol):
    async def file_issue(self, title: str, body: str, labels: list[str]) -> str: ...

    async def open_pr(self, branch: str, title: str, body: str, files: dict[str, str]) -> str: ...


class LocalBackend:
    def __init__(self, out: Path) -> None:
        self.out = out

    async def file_issue(self, title: str, body: str, labels: list[str]) -> str:
        folder = self.out / "issues"
        folder.mkdir(parents=True, exist_ok=True)
        number = len(list(folder.glob("*.md"))) + 1
        slug = _SAFE.sub("-", title.lower()).strip("-")[:50]
        path = folder / f"{number:03d}-{slug}.md"
        path.write_text(f"# {title}\n\nLabels: {', '.join(labels)}\n\n{body}\n", encoding="utf-8")
        return path.as_uri()

    async def open_pr(self, branch: str, title: str, body: str, files: dict[str, str]) -> str:
        root = self.out / "pull-request"
        for rel, content in files.items():
            target = resolve_in_scope(root / "files", rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        (root / "PR.md").write_text(f"# {title}\n\nBranch: {branch}\n\n{body}\n", encoding="utf-8")
        return (root / "PR.md").as_uri()


class GitHubBackend:
    def __init__(
        self, repo: str, token: str, tests_path: str, client: httpx.AsyncClient | None = None
    ) -> None:
        self.repo, self.tests_path = repo, tests_path.strip("/")
        self.client = client or httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "proofline",
            },
            timeout=30,
        )

    async def _call(self, method: str, url: str, **kwargs: object) -> dict[str, object]:
        response = await self.client.request(method, url, **kwargs)  # type: ignore[arg-type]
        if response.status_code >= 400:
            raise ToolError(f"GitHub {method} {url}: {response.status_code} {response.text[:300]}")
        data: dict[str, object] = response.json() if response.content else {}
        return data

    async def file_issue(self, title: str, body: str, labels: list[str]) -> str:
        data = await self._call(
            "POST",
            f"/repos/{self.repo}/issues",
            json={"title": title, "body": body, "labels": labels},
        )
        return str(data["html_url"])

    async def open_pr(self, branch: str, title: str, body: str, files: dict[str, str]) -> str:
        repo = await self._call("GET", f"/repos/{self.repo}")
        base = str(repo["default_branch"])
        ref = await self._call("GET", f"/repos/{self.repo}/git/ref/heads/{base}")
        sha = str(ref["object"]["sha"])  # type: ignore[index]
        await self._call(
            "POST", f"/repos/{self.repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": sha}
        )
        for rel, content in sorted(files.items()):
            path = f"{self.tests_path}/{rel}"
            await self._call(
                "PUT",
                f"/repos/{self.repo}/contents/{path}",
                json={
                    "message": f"test: add {rel} (Proofline)",
                    "branch": branch,
                    "content": base64.b64encode(content.encode()).decode(),
                },
            )
        pr = await self._call(
            "POST",
            f"/repos/{self.repo}/pulls",
            json={"title": title, "head": branch, "base": base, "body": body},
        )
        return str(pr["html_url"])


def build_server(*, run_id: str, public_key: str, backend: Backend, labels: list[str]) -> MCPServer:
    server = MCPServer(
        "proofline-tracker",
        instructions="Publishes only items a human approved (signed approval token required).",
        log_level="CRITICAL",
    )

    def check(token: str, kind: Literal["issue", "test_pr"], item_id: str, content: str) -> None:
        try:
            verify(public_key, token, run_id=run_id, kind=kind, item_id=item_id, content=content)
        except ApprovalError as exc:
            raise ToolError(f"refused: {exc}") from exc

    @server.tool()
    async def draft_issue(item_id: str, title: str, body: str, approval_token: str) -> str:
        """File an approved bug report as an issue. Returns the issue URL."""
        check(approval_token, "issue", item_id, issue_content(title, body))
        return await backend.file_issue(title, body, labels)

    @server.tool()
    async def open_test_pr(
        item_id: str, title: str, body: str, files: dict[str, str], approval_token: str
    ) -> str:
        """Open a pull request adding the approved test files. Returns the PR URL."""
        check(approval_token, "test_pr", item_id, pr_content(files))
        try:
            return await backend.open_pr(f"proofline/{run_id}", title, body, files)
        except WriteScopeError as exc:
            raise ToolError(str(exc)) from exc

    return server


def main() -> None:  # pragma: no cover - exercised through the stdio integration test
    env = os.environ
    config = TrackerConfig.model_validate_json(env.get("PROOFLINE_TRACKER_CONFIG", "{}"))
    backend: Backend
    if config.kind == "github":
        assert config.repo is not None
        backend = GitHubBackend(
            config.repo, env["PROOFLINE_TRACKER_GITHUB_TOKEN"], config.tests_path
        )
    else:
        backend = LocalBackend(Path(env["PROOFLINE_MCP_OUTPUT"]))
    server = build_server(
        run_id=env["PROOFLINE_MCP_RUN_ID"],
        public_key=env["PROOFLINE_TRACKER_PUBLIC_KEY"],
        backend=backend,
        labels=config.labels,
    )
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":  # pragma: no cover
    main()
