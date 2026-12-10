"""Proofline GitHub Action: start a run, wait, report back to the pull request.

- The job's result is the check: it fails on drafted bug reports (``fail-on: bugs``,
  the default), only on a run that failed (``errors``), or never (``never``).
- One comment per pull request, updated on every push instead of piling up.
- A job summary on the workflow run page.

Standard library only, so the action needs no setup step. Proofline is only ever
called inbound, so this works even when Proofline itself has no internet egress.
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
BROKEN = {"failed", "stopped", "cancelled"}
MARKER = "<!-- proofline-run -->"


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def base() -> str:
    url = env("PROOFLINE_API_URL").rstrip("/")
    if not url.startswith(("https://", "http://")):
        raise SystemExit("api-url must be an http(s) URL")
    return url


def _send(url: str, method: str, token: str, body: Any = None, accept: str = "") -> Any:
    request = urllib.request.Request(  # noqa: S310 (schemes checked by the callers)
        url,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            **({"Accept": accept} if accept else {}),
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        raw = response.read()
        kind = response.headers.get("content-type", "")
        return json.loads(raw) if raw and "json" in kind else raw.decode()


def api(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    token = env("PROOFLINE_API_KEY") or env("PROOFLINE_API_TOKEN")
    if not token:
        raise SystemExit("give api-key (a pl_ key from Settings → API keys)")
    return _send(base() + path, method, token, body)


def github(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    root = env("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    if not root.startswith(("https://", "http://")):
        raise SystemExit("GITHUB_API_URL must be an http(s) URL")
    return _send(root + path, method, env("GITHUB_TOKEN"), body, "application/vnd.github+json")


def upsert_comment(text: str) -> None:
    """One Proofline comment per pull request, edited on each push."""
    repo, pr = env("GITHUB_REPOSITORY"), env("PR_NUMBER")
    if not repo or not pr or not env("GITHUB_TOKEN"):
        return
    body = f"{MARKER}\n{text}"
    try:
        existing = github("GET", f"/repos/{repo}/issues/{pr}/comments?per_page=100") or []
        mine = next((c for c in existing if MARKER in (c.get("body") or "")), None)
        if mine:
            github("PATCH", f"/repos/{repo}/issues/comments/{mine['id']}", {"body": body})
        else:
            github("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": body})
    except urllib.error.HTTPError as exc:  # a missing permission must not hide the result
        print(f"::warning::could not comment on the pull request ({exc.code})")


def output(name: str, value: str) -> None:
    path = env("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:  # noqa: PTH123
            fh.write(f"{name}={value}\n")


def step_summary(text: str) -> None:
    path = env("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:  # noqa: PTH123
            fh.write(text + "\n")


def verdict(run: dict[str, Any], review: dict[str, Any] | None) -> tuple[bool, str]:
    """(passed, one line) for the check."""
    bugs = len((review or {}).get("bugs", []))
    humans = len((review or {}).get("needs_human", []))
    known = len((review or {}).get("known", []))
    mode = env("PROOFLINE_FAIL_ON", "bugs")
    if run["state"] in BROKEN:
        why = run.get("stop_reason") or run["state"]
        return mode == "never", f"The run did not finish: {why}"
    if run["state"] not in PARKED_OR_DONE:
        return True, "Still running after the time limit; see the review page"
    if bugs or humans:
        line = f"{bugs} bug report(s) and {humans} failure(s) wait for a human decision"
        if known:
            line += f"; {known} already reported bug(s) still fail"
        return mode != "bugs", line
    if known:  # nothing new to decide, but the application is still broken
        return mode != "bugs", f"{known} already reported bug(s) still fail, nothing new"
    return True, "No product bug found"


def summary(run: dict[str, Any], review: dict[str, Any] | None, line: str, ok: bool) -> str:
    s = run.get("summary") or {}
    icon = "✅" if ok else "❌"
    lines = [
        f"### {icon} Proofline: {line}",
        "",
        f"Run `{run['id']}` on `{run['target']}` · **{run['state']}** · "
        f"cost ${float(run.get('cost_usd') or 0):.3f}",
    ]
    if s:
        lines.append(
            f"- Tests: {s.get('passed', 0)} passed, {s.get('failed', 0)} failed, "
            f"{s.get('errors', 0)} errors"
        )
    bugs = (review or {}).get("bugs", [])
    if bugs:
        lines += ["", "| Bug report | Severity | Requirement |", "| --- | --- | --- |"]
        lines += [
            f"| {b['title']} | {b['severity']} | {b.get('criterion_id') or '?'} |" for b in bugs
        ]
    if (review or {}).get("needs_human"):
        lines.append(f"- {len(review['needs_human'])} failure(s) need a human verdict")  # type: ignore[index]
    for f in (review or {}).get("known", []):
        lines.append(f"- Still failing: {f.get('summary') or f.get('node_id')}")
    lines += [
        "",
        f"[Review and approve]({base()}/review/{run['id']}) · "
        f"[Download everything]({base()}/review/{run['id']}/download/run.zip)",
        "",
        "_Each bug report carries the recorded request and response. Nothing is filed "
        "until a person approves it._",
    ]
    return "\n".join(lines)


def main() -> int:
    body: dict[str, Any] = {}
    if env("PROOFLINE_PROJECT"):
        body["project"] = env("PROOFLINE_PROJECT")
    elif env("PROOFLINE_TARGET"):
        body["target"] = env("PROOFLINE_TARGET")
    else:
        raise SystemExit("give project (its slug, from the project's page)")
    if env("PROOFLINE_MAX_USD"):
        body["max_usd"] = float(env("PROOFLINE_MAX_USD"))
    created = api("POST", "/api/runs", body)
    run_id = created["id"]
    print(f"Proofline run {run_id} queued: {base()}/review/{run_id}")
    output("run-id", run_id)
    deadline = time.monotonic() + 60 * float(env("PROOFLINE_TIMEOUT_MINUTES", "40"))
    poll = float(env("PROOFLINE_POLL_SECONDS", "15"))
    run = created
    while time.monotonic() < deadline:
        run = api("GET", f"/api/runs/{run_id}")
        if run["state"] in PARKED_OR_DONE:
            break
        time.sleep(poll)
    review = None
    if run["state"] in PARKED_OR_DONE - BROKEN:
        review = api("GET", f"/api/runs/{run_id}/review")
    ok, line = verdict(run, review)
    text = summary(run, review, line, ok)
    output("state", run["state"])
    output("bug-reports", str(len((review or {}).get("bugs", []))))
    output("passed", "true" if ok else "false")
    step_summary(text)
    upsert_comment(text)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except urllib.error.HTTPError as exc:
        print(f"Proofline API error {exc.code}: {exc.read().decode()[:500]}", file=sys.stderr)
        sys.exit(1)
