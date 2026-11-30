"""Hard caps per run: dollars, wall-clock time and tool calls per agent turn."""

from __future__ import annotations

import asyncio
import time

from pydantic import BaseModel, Field


class BudgetExceededError(RuntimeError):
    """Raised when a cap is hit. The run stops cleanly and records ``reason``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BudgetLimits(BaseModel):
    max_usd: float = Field(default=1.50, gt=0)
    max_seconds: float = Field(default=3600, gt=0)
    max_tool_calls_per_turn: int = Field(default=40, ge=1)


class Budget:
    """Shared by every agent in a run. Safe to use from concurrent tasks."""

    def __init__(self, limits: BudgetLimits | None = None) -> None:
        self.limits = limits or BudgetLimits()
        self.spent_usd = 0.0
        self.calls = 0
        self._started = time.monotonic()
        self._lock = asyncio.Lock()
        self.spent_by_agent: dict[str, float] = {}

    @property
    def elapsed_s(self) -> float:
        return time.monotonic() - self._started

    @property
    def remaining_usd(self) -> float:
        return max(self.limits.max_usd - self.spent_usd, 0.0)

    def check(self) -> None:
        """Call before starting paid or slow work."""
        if self.spent_usd >= self.limits.max_usd:
            raise BudgetExceededError(
                f"dollar budget exhausted: ${self.spent_usd:.4f} of ${self.limits.max_usd:.2f}"
            )
        if self.elapsed_s >= self.limits.max_seconds:
            raise BudgetExceededError(
                f"time budget exhausted: {self.elapsed_s:.0f}s of {self.limits.max_seconds:.0f}s"
            )

    async def charge(self, usd: float, agent: str = "unknown") -> None:
        async with self._lock:
            self.spent_usd += usd
            self.calls += 1
            self.spent_by_agent[agent] = self.spent_by_agent.get(agent, 0.0) + usd
        self.check()
