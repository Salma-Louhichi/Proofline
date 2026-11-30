"""Run configuration, frozen into the run when it is created.

A run records the model, caps and input files it was started with, so a
resumed run (possibly on another worker) behaves exactly like the original.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from proofline.guardrails import PolicyViolation
from proofline.llm.pricing import PriceTable

if TYPE_CHECKING:
    from proofline.config import Settings
    from proofline.guardrails.targets import Target

MAX_USD_CEILING = 5.0


class RunOptions(BaseModel):
    max_usd: float | None = Field(default=None, gt=0, le=MAX_USD_CEILING)
    model: str | None = Field(default=None, max_length=100)
    plan_review: bool = Field(default=False, description="Gate 1: a human approves the plan.")
    publish_tests: bool = Field(default=True, description="Propose the suite as a pull request.")
    max_repairs: int = Field(default=3, ge=0, le=3, description="Repair attempts per test.")


def build_run_config(target: Target, settings: Settings, options: RunOptions) -> dict[str, Any]:
    if target.stories is None or target.openapi is None:
        raise PolicyViolation(f"target '{target.name}' has no stories or openapi file registered")
    model = options.model or settings.llm_model
    PriceTable.load().price(model)  # unpriced models are refused up front
    return {
        "model": model,
        "max_usd": options.max_usd or settings.max_usd_per_run,
        "max_minutes": settings.max_minutes_per_run,
        "max_tool_calls_per_turn": settings.max_tool_calls_per_turn,
        "parallel_authors": settings.parallel_authors,
        "coverage_repair": True,
        "plan_review": options.plan_review,
        "publish_tests": options.publish_tests,
        "max_repairs": options.max_repairs,
        "stories": str(Path(target.stories).resolve()),
        "openapi": str(Path(target.openapi).resolve()),
    }
