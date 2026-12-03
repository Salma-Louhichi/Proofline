"""Proofline GitHub Action: start a run, wait, comment a summary on the pull request.

Standard library only, so the action needs no setup step.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

PARKED_OR_DONE = {
    "awaiting_approval",
    "plan_review",
    "completed",
    "published",
    "closed",
    "failed",
    "cancelled",
    "stopped",
}


def api(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    url = os.environ["PROOFLINE_API_URL"].rstrip("/") + path
    if not url.startswith(("https://", "http://")):
        raise SystemExit("api-url must be an http(s) URL")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(  # noqa: S310 (scheme checked above)
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {os.environ['PROOFLINE_API_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        raw = response.read()
        ctype = response.headers.get("content-type", "")
        return json.loads(raw) if "json" in ctype else raw.decode()


def comment(text: str) -> None:
    repo, pr = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("PR_NUMBER")
    if not repo or not pr:
        print(text)
        return
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues/{pr}/comments",
        data=json.dumps({"body": text}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    urllib.request.urlopen(request, timeout=30).close()  # noqa: S310


def output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:  # noqa: PTH123
            fh.write(f"{name}={value}\n")


def summary(run: dict[str, Any], review: dict[str, Any] | None) -> str:
    base = os.environ["PROOFLINE_API_URL"].rstrip("/")
    s = run.get("summary") or {}
    lines = [
        f"### Proofline run `{run['id']}`: **{run['state']}**",
        "",
        f"- Target `{run['target']}` · cost ${run['cost_usd']:.3f}",
    ]
    if s:
        lines.append(
            f"- Tests: {s.get('passed', 0)} passed, {s.get('failed', 0)} failed, "
            f"{s.get('errors', 0)} errors"
        )
    if review:
        bugs = review.get("bugs", [])
        if bugs:
            lines += ["", f"**{len(bugs)} bug report(s) waiting for approval:**"]
            lines += [
                f"- {b['title']} ({b['severity']}, {b.get('criterion_id') or '?'})" for b in bugs
            ]
        if review.get("needs_human"):
            lines.append(f"- {len(review['needs_human'])} failure(s) need a human verdict")
    lines += [
        "",
        f"[Review and approve]({base}/review/{run['id']}) · "
        f"[Report]({base}/api/runs/{run['id']}/report)",
        "",
        "_Nothing is filed until a human approves it._",
    ]
    return "\n".join(lines)


def main() -> int:
    created = api(
        "POST",
        "/api/runs",
        {
            "target": os.environ["PROOFLINE_TARGET"],
            "max_usd": float(os.environ.get("PROOFLINE_MAX_USD", "1.5")),
        },
    )
    run_id = created["id"]
    print(f"Proofline run {run_id} queued")
    output("run-id", run_id)
    deadline = time.monotonic() + 60 * float(os.environ.get("PROOFLINE_TIMEOUT_MINUTES", "40"))
    run = created
    while time.monotonic() < deadline:
        run = api("GET", f"/api/runs/{run_id}")
        if run["state"] in PARKED_OR_DONE:
            break
        time.sleep(15)
    review = None
    if run["state"] in {"awaiting_approval", "plan_review"}:
        review = api("GET", f"/api/runs/{run_id}/review")
    output("state", run["state"])
    output("bug-reports", str(len((review or {}).get("bugs", []))))
    comment(summary(run, review))
    print(f"Proofline run {run_id}: {run['state']}")
    return 1 if run["state"] in {"failed", "stopped"} else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as exc:
        print(f"Proofline API error {exc.code}: {exc.read().decode()[:500]}", file=sys.stderr)
        sys.exit(1)
