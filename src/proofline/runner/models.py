"""Results of a sandboxed test run."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field, computed_field


class Outcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    SKIPPED = "skipped"


class CaseResult(BaseModel):
    """One test case, as reported in the JUnit XML file."""

    node_id: str = Field(description="classname::name, stable across reruns.")
    name: str
    classname: str
    outcome: Outcome
    duration_s: float = 0.0
    message: str | None = None
    details: str | None = None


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
