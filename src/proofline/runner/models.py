"""Results of a sandboxed test run."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, computed_field


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


_NODE = re.compile(
    # Parametrize ids are free text (emails, spaces, symbols); node ids reach
    # docker as separate argv entries, never through a shell.
    r"^[A-Za-z0-9_][A-Za-z0-9_./-]*\.py(::Test[A-Za-z0-9_]*)?::[A-Za-z0-9_]+(\[[^\]\x00-\x1f]+\])?$"
)


def is_safe_node(node: str) -> bool:
    """A pytest node id with no option-like or path-escaping parts."""
    path = node.split("::", 1)[0]
    return bool(_NODE.match(node)) and ".." not in path and not node.startswith("-")


class HttpExchange(BaseModel):
    """One request a test sent through the ``api`` client, recorded in the sandbox
    (secrets masked there). Untrusted: written by the sandbox, bounded here."""

    method: str = Field(max_length=10)
    url: str = Field(max_length=2000)
    path: str = Field(max_length=2000)
    kind: Literal["api", "page"] = "api"
    request_body: str = Field(default="", max_length=4000)
    status: int | None = None
    response_body: str = Field(default="", max_length=4000)
    error: str = Field(default="", max_length=200)
    replay_status: int | None = None
    replay_body: str = Field(default="", max_length=4000)
    replay_note: str = Field(default="", max_length=200)


class CaseResult(BaseModel):
    """One test case, as reported in the JUnit XML file."""

    node_id: str = Field(description="classname::name, stable across reruns.")
    name: str
    classname: str
    outcome: Outcome
    duration_s: float = 0.0
    message: str | None = None
    details: str | None = None
    http: list[HttpExchange] = Field(default_factory=list, max_length=10)

    @property
    def last_exchange(self) -> HttpExchange | None:
        return self.http[-1] if self.http else None

    @property
    def pytest_node(self) -> str:
        """``us08.test_cart`` + ``test_x[chromium]`` -> ``us08/test_cart.py::test_x[chromium]``.

        JUnit puts test classes into ``classname`` too (``us09.test_ui.TestUS09``);
        trailing segments named like pytest classes (``Test*``) become ``::Class``.
        """
        parts = self.classname.split(".") if self.classname else ["test"]
        classes: list[str] = []
        while len(parts) > 1 and parts[-1][:4] == "Test":
            classes.insert(0, parts.pop())
        return "::".join([f"{'/'.join(parts)}.py", *classes, self.name])


class RunSummary(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    duration_s: float = 0.0

    @classmethod
    def of(cls, cases: list[CaseResult], duration_s: float) -> RunSummary:
        counts = {o: sum(1 for c in cases if c.outcome is o) for o in Outcome}
        return cls(
            total=len(cases),
            passed=counts[Outcome.PASSED],
            failed=counts[Outcome.FAILED],
            errors=counts[Outcome.ERROR],
            skipped=counts[Outcome.SKIPPED],
            duration_s=duration_s,
        )


class SandboxResult(BaseModel):
    run_id: str
    exit_code: int | None
    timed_out: bool = False
    cases: list[CaseResult] = Field(default_factory=list)
    summary: RunSummary = Field(default_factory=RunSummary)
    artifacts_dir: Path
    log_tail: str = ""
    network_violations: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ok(self) -> bool:
        """True when the sandbox ran to completion and every collected test passed."""
        return (
            not self.timed_out
            and self.exit_code == 0
            and self.summary.failed == 0
            and self.summary.errors == 0
        )
