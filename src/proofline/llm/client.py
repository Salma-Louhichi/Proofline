"""LLM clients: an OpenAI-compatible one (Azure OpenAI, OpenAI, Ollama) and a fake.

Every completion is priced and charged to the run's Budget *before* the result
is returned, so a run can never spend past its cap by more than one call.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any, Protocol

from openai import AsyncOpenAI

from proofline.llm.budget import Budget
from proofline.llm.pricing import PriceTable
from proofline.llm.redaction import Redactor
from proofline.llm.types import Completion, Message, ToolCall, ToolSpec, Usage
from proofline.telemetry import tracer

CALL_TIMEOUT_S = 120.0


class LLMClient(Protocol):
    model: str

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolSpec] = (),
        agent: str = "unknown",
        json_schema: dict[str, Any] | None = None,
    ) -> Completion: ...


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        budget: Budget,
        prices: PriceTable | None = None,
        redactor: Redactor | None = None,
        temperature: float | None = 0.0,
        reasoning_effort: str | None = None,
        max_output_tokens: int = 4096,
        sdk: AsyncOpenAI | None = None,
    ) -> None:
        self.model = model
        self.budget = budget
        self.prices = prices or PriceTable.load()
        self.prices.price(model)  # fail at start-up, not mid-run, if the model is unpriced
        self.redactor = redactor or Redactor([api_key], patterns=False)
        self.temperature = temperature
        self.reasoning_effort = reasoning_effort
        self.max_output_tokens = max_output_tokens
        # Rate limits (429) are retried with the SDK's backoff; 8 attempts ride out a busy minute.
        # The library waits 10 minutes per attempt by default: one dead connection would
        # freeze a run for an hour and a half. Answers take seconds; retry after two minutes.
        self._sdk = sdk or AsyncOpenAI(
            base_url=base_url, api_key=api_key, max_retries=8, timeout=CALL_TIMEOUT_S
        )

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolSpec] = (),
        agent: str = "unknown",
        json_schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.budget.check()
        payload: list[dict[str, Any]] = []
        for message in messages:
            data = message.to_openai()
            if isinstance(data.get("content"), str):
                data["content"] = self.redactor(data["content"])
            payload.append(data)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": payload,
            "max_completion_tokens": self.max_output_tokens,
        }
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        if self.reasoning_effort is not None:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if tools:
            kwargs["tools"] = [t.to_openai() for t in tools]
        if json_schema is not None:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "output", "schema": json_schema, "strict": False},
            }
        with tracer().start_as_current_span(f"chat {self.model}") as span:
            span.set_attribute("gen_ai.operation.name", "chat")
            span.set_attribute("gen_ai.request.model", self.model)
            span.set_attribute("proofline.agent", agent)
            response = await self._sdk.chat.completions.create(**kwargs)
            span.set_attribute("gen_ai.response.model", response.model or self.model)
            choice = response.choices[0]
            raw = response.usage
            usage = Usage()
            if raw is not None:
                details = raw.prompt_tokens_details
                usage = Usage(
                    prompt_tokens=raw.prompt_tokens,
                    completion_tokens=raw.completion_tokens,
                    cached_prompt_tokens=(details.cached_tokens or 0) if details else 0,
                )
            cost = self.prices.cost(self.model, usage)
            span.set_attribute("gen_ai.usage.input_tokens", usage.prompt_tokens)
            span.set_attribute("gen_ai.usage.output_tokens", usage.completion_tokens)
            span.set_attribute("proofline.cached_input_tokens", usage.cached_prompt_tokens)
            span.set_attribute("proofline.cost_usd", cost)
        tool_calls = [
            ToolCall(id=c.id, name=c.function.name, arguments=c.function.arguments)
            for c in (choice.message.tool_calls or [])
            if c.type == "function"
        ]
        completion = Completion(
            message=Message(
                role="assistant", content=choice.message.content, tool_calls=tool_calls
            ),
            usage=usage,
            model=response.model or self.model,
            cost_usd=cost,
            finish_reason=choice.finish_reason,
        )
        await self.budget.charge(cost, agent)
        return completion


Step = Completion | str | dict[str, Any]
Script = Callable[[Sequence[Message], Sequence[ToolSpec]], Step]


class FakeLLMClient:
    """Replays scripted replies. Used by unit tests and recorded-session replays.

    Each step is either a Completion, a plain string (assistant text), a dict
    (serialised as JSON assistant text), or a callable that builds the reply
    from the request.
    """

    model = "fake"

    def __init__(
        self,
        steps: Sequence[Step | Script],
        budget: Budget | None = None,
        cost_per_call: float = 0.0,
    ) -> None:
        self._steps = list(steps)
        self.budget = budget or Budget()
        self.cost_per_call = cost_per_call
        self.requests: list[tuple[list[Message], list[ToolSpec]]] = []

    @staticmethod
    def tool_call(name: str, call_id: str = "call_1", **arguments: Any) -> Completion:
        call = ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))
        return Completion(message=Message(role="assistant", tool_calls=[call]), model="fake")

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[ToolSpec] = (),
        agent: str = "unknown",
        json_schema: dict[str, Any] | None = None,
    ) -> Completion:
        self.budget.check()
        self.requests.append((list(messages), list(tools)))
        if not self._steps:
            raise AssertionError("FakeLLMClient ran out of scripted replies")
        step = self._steps.pop(0)
        if callable(step):
            step = step(messages, tools)
        if isinstance(step, dict):
            step = json.dumps(step)
        if isinstance(step, str):
            step = Completion(message=Message(role="assistant", content=step), model="fake")
        completion = step.model_copy(update={"cost_usd": self.cost_per_call})
        await self.budget.charge(self.cost_per_call, agent)
        return completion
