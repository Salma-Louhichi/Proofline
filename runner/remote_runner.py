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
import urllib.request
from pathlib import Path

SUITE = Path("/tmp/suite")  # noqa: S108
ARTIFACTS = Path("/tmp/artifacts")  # noqa: S108
BATCH_TIMEOUT_S = 600


def _request(url: str, data: bytes | None = None) -> bytes:
    headers = {"X-Proofline-Runner": os.environ["PROOFLINE_RUNNER_TOKEN"]}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as response:  # noqa: S310 (URL set by Proofline)
        body: bytes = response.read()
        return body


def main() -> int:
    archive = _request(os.environ["PROOFLINE_SUITE_URL"])
    SUITE.mkdir(parents=True, exist_ok=True)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        tar.extractall(SUITE, filter="data")  # "data" refuses absolute paths and links
    os.environ["PROOFLINE_VIOLATIONS_FILE"] = str(ARTIFACTS / "violations.jsonl")
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        "proofline_sandbox",
        "-p",
        "no:cacheprovider",
        "--import-mode=importlib",
        f"--rootdir={SUITE}",
        f"--junitxml={ARTIFACTS}/junit.xml",
        "-o",
        "junit_family=xunit2",
        f"--output={ARTIFACTS}/playwright",
        "-q",
        "-rA",
        "--color=no",
        *json.loads(os.environ.get("PROOFLINE_PYTEST_ARGS", "[]")),
    ]
    timed_out = False
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=BATCH_TIMEOUT_S, check=False
        )
        exit_code: int | None = done.returncode
        log = done.stdout + done.stderr
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = None, True
        log = str(exc.stdout or "")
    junit = ARTIFACTS / "junit.xml"
    violations = ARTIFACTS / "violations.jsonl"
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
