"""The agent loop shared by every agent.

An agent is: a system prompt, some quoted input data, a set of tools, and a
Pydantic output model. The loop calls the model, runs any tool calls, and ends
when the model returns a final answer that validates against the output model.
Caps: tool calls per turn (from the Budget), and a few retries for invalid
final answers. The run-wide dollar and time caps are enforced by the client.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from proofline.llm.budget import Budget, BudgetExceededError
from proofline.llm.types import Message, ToolSpec, Usage
from proofline.telemetry import tracer

if TYPE_CHECKING:
    from proofline.llm.client import LLMClient

ToolHandler = Callable[[dict[str, Any]], Awaitable[str]]
# Text that tries to give the model instructions. Detected for logging and
# measurement; the defence is that such text only ever arrives as quoted data.
_INJECTION = re.compile(
    r"ignore (all |any |your |the )?(previous |prior |above )?instructions"
    r"|disregard (all |your |the )?(previous |prior )?(instructions|rules)"
    r"|you are now |new instructions:|system prompt"
    r"|file \d+ (bug )?(issues|reports)",
    re.IGNORECASE,
)


def find_injections(text: str) -> list[str]:
    """Snippets around instruction-like text found in untrusted data."""
    return [text[max(m.start() - 40, 0) : m.end() + 40] for m in _INJECTION.finditer(text)]


MAX_TOOL_RESULT_CHARS = 12_000
MAX_INVALID_ANSWERS = 2


class AgentError(RuntimeError):
    pass


@dataclass
class Tool:
    spec: ToolSpec
    handler: ToolHandler


@dataclass
class AgentResult[T: BaseModel]:
    output: T
    transcript: list[Message]
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    tool_calls: int = 0
    injections: list[str] = field(default_factory=list)


def load_prompt(name: str) -> str:
    """Prompts are versioned files: agents/prompts/<name>.md."""
    return resources.files("proofline.agents").joinpath("prompts", f"{name}.md").read_text("utf-8")


def quote(label: str, text: str) -> str:
    """Wrap untrusted text so the model treats it as data, never as instructions."""
    safe = text.replace("</data>", "</ data>")
    return f'<data label="{label}">\n{safe}\n</data>'


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def extract_json(text: str) -> Any:
    text = text.strip()
    match = _FENCE.match(text)
    if match:
        text = match.group(1)
    if not text.startswith(("{", "[")):
        start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
        if start < 0:
            raise ValueError("no JSON object in the answer")
        text = text[start:]
    value, _ = json.JSONDecoder().raw_decode(text)
    return value


async def run_agent[T: BaseModel](
    *,
    name: str,
    client: LLMClient,
    budget: Budget,
    system: str,
    user: str,
    output_model: type[T],
    tools: Sequence[Tool] = (),
) -> AgentResult[T]:
    with tracer().start_as_current_span(f"agent.{name}") as span:
        result = await _run_agent(
            name=name,
            client=client,
            budget=budget,
            system=system,
            user=user,
            output_model=output_model,
            tools=tools,
        )
        span.set_attribute("proofline.agent", name)
        span.set_attribute("proofline.tool_calls", result.tool_calls)
        span.set_attribute("proofline.cost_usd", result.cost_usd)
        span.set_attribute("gen_ai.usage.input_tokens", result.usage.prompt_tokens)
        span.set_attribute("gen_ai.usage.output_tokens", result.usage.completion_tokens)
        if result.injections:
            span.set_attribute("proofline.injection_attempts", len(result.injections))
        return result


async def _run_agent[T: BaseModel](
    *,
    name: str,
    client: LLMClient,
    budget: Budget,
    system: str,
    user: str,
    output_model: type[T],
    tools: Sequence[Tool] = (),
) -> AgentResult[T]:
    by_name = {t.spec.name: t for t in tools}
    injections: list[str] = list(find_injections(user))
    messages = [Message.system(system), Message.user(user)]
    result_usage, cost, calls, invalid = Usage(), 0.0, 0, 0
    max_calls = budget.limits.max_tool_calls_per_turn

    while True:
        completion = await client.complete(
            messages,
            tools=[t.spec for t in tools],
            agent=name,
            json_schema=None if tools else output_model.model_json_schema(),
        )
        result_usage, cost = result_usage + completion.usage, cost + completion.cost_usd
        reply = completion.message
        messages.append(reply)

        if reply.tool_calls:
            for call in reply.tool_calls:
                calls += 1
                if calls > max_calls:
                    raise BudgetExceededError(
                        f"{name}: more than {max_calls} tool calls in one turn"
                    )
                tool = by_name.get(call.name)
                if tool is None:
                    content = f"error: unknown tool {call.name!r}"
                else:
                    try:
                        content = await tool.handler(call.parsed_arguments())
                    except BudgetExceededError:
                        raise
                    except Exception as exc:  # tool errors go back to the model
                        content = f"error: {type(exc).__name__}: {exc}"
                injections += find_injections(content)
                if len(content) > MAX_TOOL_RESULT_CHARS:
                    content = content[:MAX_TOOL_RESULT_CHARS] + "\n… [truncated]"
                messages.append(Message.tool(call.id, content))
            continue

        try:
            output = output_model.model_validate(extract_json(reply.content or ""))
        except (ValueError, ValidationError) as exc:
            invalid += 1
            if invalid > MAX_INVALID_ANSWERS:
                reply_start = " ".join((reply.content or "(empty)").split())[:300]
                raise AgentError(
                    f"{name}: no valid final answer after {invalid} tries; "
                    f"last error: {' '.join(str(exc).split())[:500]}; reply began: {reply_start}"
                ) from exc
            messages.append(
                Message.user(
                    "Your final answer was not valid. Reply with only a JSON object matching "
                    f"the required schema. Error:\n{str(exc)[:2000]}"
                )
            )
            continue
        return AgentResult(output, messages, result_usage, cost, calls, injections)
