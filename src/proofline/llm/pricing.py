"""Price table. Unknown models fail closed, so a budget can never be bypassed.

Prices live in prices.yaml (US dollars per million tokens) and are checked by
hand against the provider's price page; the file records when.
"""

from __future__ import annotations

from importlib import resources
from typing import TYPE_CHECKING, Self

import yaml
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from pathlib import Path

    from proofline.llm.types import Usage


class UnknownModelPriceError(KeyError):
    pass


class ModelPrice(BaseModel):
    input: float = Field(ge=0, description="USD per 1M uncached input tokens")
    cached_input: float | None = Field(default=None, ge=0)
    output: float = Field(ge=0, description="USD per 1M output tokens")


class PriceTable(BaseModel):
    checked_on: str
    source: str
    models: dict[str, ModelPrice]

    @classmethod
    def load(cls, path: Path | None = None) -> Self:
        if path is None:
            text = resources.files("proofline.llm").joinpath("prices.yaml").read_text("utf-8")
        else:
            text = path.read_text("utf-8")
        return cls.model_validate(yaml.safe_load(text))

    def price(self, model: str) -> ModelPrice:
        # Exact name first, then the longest known prefix ("gpt-4.1-mini-2025-04-14").
        if model in self.models:
            return self.models[model]
        prefixes = [name for name in self.models if model.startswith(name)]
        if not prefixes:
            raise UnknownModelPriceError(
                f"no price for model {model!r}; add it to prices.yaml or set PROOFLINE_LLM_PRICE_*"
            )
        return self.models[max(prefixes, key=len)]

    def cost(self, model: str, usage: Usage) -> float:
        p = self.price(model)
        cached = usage.cached_prompt_tokens
        cached_rate = p.cached_input if p.cached_input is not None else p.input
        uncached = max(usage.prompt_tokens - cached, 0)
        return (
            uncached * p.input + cached * cached_rate + usage.completion_tokens * p.output
        ) / 1e6
