from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from proofline.bench import score as score_mod
from proofline.bench.score import score_suite
from proofline.runner.models import CaseResult, Outcome, RunSummary, SandboxResult


def result(outcomes: dict[str, Outcome]) -> SandboxResult:
    cases = [
        CaseResult(node_id=f"m::{name}", name=name, classname="m", outcome=o)
        for name, o in outcomes.items()
    ]
    return SandboxResult(
        run_id="r", exit_code=0, cases=cases, summary=RunSummary.of(cases, 1.0),
        artifacts_dir=Path(),
    )  # fmt: skip


P, F = Outcome.PASSED, Outcome.FAILED

RUNS = {
    "clean": {"test_tc001": P, "test_tc002": P, "test_tc003": F},
    "B01": {"test_tc001": F, "test_tc002": P, "test_tc003": F},  # caught by tc001
    "B02": {"test_tc001": P, "test_tc002": P, "test_tc003": F},  # missed
    "B03": {"test_tc001": P, "test_tc002": P, "test_tc003": F},  # only a stale failure
}


@pytest.fixture
def fake_variants(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    async def fake_run_variant(*, variant: str, patch: Path | None, **_: Any) -> SandboxResult:
        seen.append(variant)
        if variant == "B04":
            raise RuntimeError("patch does not apply: boom")
        assert (patch is None) == (variant == "clean")
        return result(RUNS[variant])

    monkeypatch.setattr(score_mod, "run_variant", fake_run_variant)
    return seen


async def test_scoring_rules(fake_variants: list[str], repo_root: Path, tmp_path: Path) -> None:
    score = await score_suite(
        suite=tmp_path, bench_dir=repo_root / "benchmark", artifacts=tmp_path,
        only=["B01", "B02", "B03", "B04"],
    )  # fmt: skip
    by_id = {b.variant: b for b in score.bugs}
    assert by_id["B01"].detecting == ["m::test_tc001"]
    assert not by_id["B02"].detected
    assert not by_id["B03"].detected  # failing on clean never counts as a detection
    assert by_id["B04"].error is not None
    assert score.detected == 1
    assert score.false_alarms == 1
    assert score.validity == pytest.approx(2 / 3)
    assert fake_variants[0] == "clean"

    markdown = score.markdown()
    assert "Detected: **1 of 4**" in markdown
    assert (
        "| B01 Cart subtotal ignores quantities | api_logic | US-08 | ✅ | `test_tc001` |"
        in markdown
    )
    assert "⚠️ error" in markdown
    assert "- `m::test_tc003`" in markdown
