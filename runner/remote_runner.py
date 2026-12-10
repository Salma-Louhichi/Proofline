"""Entry point of the runner image when it runs as an Azure Container Apps Job.

Downloads the suite with a one-off token, runs pytest with the sandbox plugin
(network guard, fixtures), and posts JUnit, the log and the violation count
back. Standard library only, so the image needs nothing extra.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

BATCH_TIMEOUT_S = 600
ATTEMPTS = 5
RETRY_S = 2.0


def _request(url: str, data: bytes | None = None) -> bytes:
    headers = {"X-Proofline-Runner": os.environ["PROOFLINE_RUNNER_TOKEN"]}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")  # noqa: S310
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as response:  # noqa: S310 (URL set by Proofline)
                body: bytes = response.read()
                return body
        except urllib.error.HTTPError as exc:
            if exc.code == 409 and data is not None and attempt > 1:
                return b""  # the earlier attempt was stored; only its answer was lost
            if exc.code not in (429, 500, 502, 503, 504) or attempt == ATTEMPTS:
                raise
        except OSError:  # refused, reset, timed out: the API may be restarting
            if attempt == ATTEMPTS:
                raise
        time.sleep(RETRY_S * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


def main() -> int:
    archive = _request(os.environ["PROOFLINE_SUITE_URL"])
    # Private (mode 700) directories; pytest runs inside the suite, so the paths
    # Proofline sends (test folders, node ids) are relative to it.
    work = Path(tempfile.mkdtemp(prefix="proofline-"))
    suite, artifacts = work / "suite", work / "artifacts"
    suite.mkdir()
    artifacts.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        tar.extractall(suite, filter="data")  # "data" refuses absolute paths and links
    os.environ["PROOFLINE_VIOLATIONS_FILE"] = str(artifacts / "violations.jsonl")
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "proofline_sandbox",
        "-p",
        "no:cacheprovider",
        "--import-mode=importlib",
        f"--rootdir={suite}",
        f"--junitxml={artifacts}/junit.xml",
        "-o",
        "junit_family=xunit2",
        f"--output={artifacts}/playwright",
        "-q",
        "-rA",
        "--color=no",
        *json.loads(os.environ.get("PROOFLINE_PYTEST_ARGS", "[]")),
    ]
    timed_out = False
    try:
        done = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=BATCH_TIMEOUT_S,
            check=False,
            cwd=suite,
        )
        exit_code: int | None = done.returncode
        log = done.stdout + done.stderr
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = None, True
        log = str(exc.stdout or "")
    junit = artifacts / "junit.xml"
    violations = artifacts / "violations.jsonl"
    result = {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "log": log[-200_000:],
        "junit_xml": junit.read_text(errors="replace") if junit.exists() else "",
        "violations": len(violations.read_text().splitlines()) if violations.exists() else 0,
    }
    _request(os.environ["PROOFLINE_RESULT_URL"], json.dumps(result).encode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
