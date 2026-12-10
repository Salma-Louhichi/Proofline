from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from proofline.llm.budget import Budget, BudgetExceededError, BudgetLimits
from proofline.llm.client import FakeLLMClient, OpenAICompatibleClient
from proofline.llm.pricing import ModelPrice, PriceTable, UnknownModelPriceError
from proofline.llm.redaction import MASK, Redactor
from proofline.llm.types import Message, ToolCall, ToolSpec, Usage

PRICES = PriceTable(
    checked_on="2026-11-30",
    source="test",
    models={
        "m-small": ModelPrice(input=0.4, cached_input=0.1, output=1.6),
        "m-small-pro": ModelPrice(input=2.0, output=8.0),
    },
)


def test_cost_uses_cached_rate_and_output_rate() -> None:
    usage = Usage(prompt_tokens=1_000_000, cached_prompt_tokens=400_000, completion_tokens=500_000)
    assert PRICES.cost("m-small", usage) == pytest.approx(0.6 * 0.4 + 0.4 * 0.1 + 0.5 * 1.6)


def test_longest_prefix_wins_and_unknown_models_fail_closed() -> None:
    assert PRICES.price("m-small-2026-01-01").input == 0.4
    assert PRICES.price("m-small-pro-preview").input == 2.0
    with pytest.raises(UnknownModelPriceError):
        PRICES.price("mystery")


def test_packaged_price_table_loads() -> None:
    assert PriceTable.load().price("fake").output == 0.0


def test_usage_adds_up() -> None:
    total = Usage(prompt_tokens=1, completion_tokens=2) + Usage(
        prompt_tokens=3, cached_prompt_tokens=1
    )
    assert total == Usage(prompt_tokens=4, cached_prompt_tokens=1, completion_tokens=2)


async def test_budget_stops_at_dollar_cap_and_tracks_agents() -> None:
    budget = Budget(BudgetLimits(max_usd=0.10))
    await budget.charge(0.06, "planner")
    with pytest.raises(BudgetExceededError, match="dollar budget"):
        await budget.charge(0.05, "author")
    assert budget.spent_by_agent == {"planner": 0.06, "author": 0.05}
    assert budget.remaining_usd == 0.0


def test_budget_time_cap() -> None:
    budget = Budget(BudgetLimits(max_seconds=0.000001))
    with pytest.raises(BudgetExceededError, match="time budget"):
        budget.check()


def test_redactor_masks_registered_secrets_and_patterns() -> None:
    redact = Redactor(["super-secret-key"])
    text = (
        "key super-secret-key, Authorization: Bearer abcdefghijklmnop1234 "  # gitleaks:allow (fake)
        "password=hunter2hunter sk-abcdefghijklmnopqrstuvwxyz ghp_" + "a" * 36
    )
    out = redact(text)
    for leaked in ("super-secret-key", "abcdefghijklmnop1234", "hunter2hunter", "sk-abc", "ghp_a"):
        assert leaked not in out
    assert out.count(MASK) == 5


def test_prompt_redactor_keeps_test_data() -> None:
    redact = Redactor(["real-api-key-123"], patterns=False)
    assert redact("password: alice-pass-123, key real-api-key-123") == (
        f"password: alice-pass-123, key {MASK}"
    )


def test_message_and_tool_serialisation() -> None:
    call = ToolCall(id="c1", name="write_test", arguments='{"path": "x"}')
    data = Message(role="assistant", tool_calls=[call]).to_openai()
    assert data["tool_calls"][0]["function"] == {"name": "write_test", "arguments": '{"path": "x"}'}
    assert Message.tool("c1", "ok").to_openai()["tool_call_id"] == "c1"
    spec = ToolSpec(name="t", description="d", parameters={"type": "object"})
    assert spec.to_openai()["function"]["name"] == "t"
    with pytest.raises(ValueError, match="JSON object"):
        ToolCall(id="c", name="t", arguments="[1]").parsed_arguments()


# -- OpenAI-compatible client with a stub SDK --------------------------------------


class StubCompletions:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.kwargs: dict[str, Any] = {}

    async def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        return self.response


def stub_sdk(content: str | None, tool_calls: list[Any] | None = None) -> Any:
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    usage = SimpleNamespace(
        prompt_tokens=1000,
        completion_tokens=100,
        prompt_tokens_details=SimpleNamespace(cached_tokens=200),
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="stop")],
        usage=usage,
        model="m-small",
    )
    return SimpleNamespace(chat=SimpleNamespace(completions=StubCompletions(response)))


async def test_client_prices_charges_and_redacts() -> None:
    sdk = stub_sdk("hello")
    budget = Budget()
    client = OpenAICompatibleClient(
        base_url="http://x", api_key="sk-live-secret-123", model="m-small",  # gitleaks:allow
        budget=budget, prices=PRICES, sdk=sdk,
    )  # fmt: skip
    tools = [ToolSpec(name="t", description="d", parameters={"type": "object"})]
    completion = await client.complete(
        [Message.user("my key is sk-live-secret-123")], tools=tools, agent="planner"
    )
    sent = sdk.chat.completions.kwargs
    assert "sk-live-secret-123" not in sent["messages"][0]["content"]
    assert sent["tools"][0]["function"]["name"] == "t"
    assert sent["temperature"] == 0.0
    expected = (800 * 0.4 + 200 * 0.1 + 100 * 1.6) / 1e6
    assert completion.cost_usd == pytest.approx(expected)
    assert budget.spent_by_agent["planner"] == pytest.approx(expected)
    assert completion.message.content == "hello"


async def test_client_parses_tool_calls_and_json_schema() -> None:
    call = SimpleNamespace(
        id="c1", type="function", function=SimpleNamespace(name="t", arguments="{}")
    )
    sdk = stub_sdk(None, [call])
    client = OpenAICompatibleClient(
        base_url="http://x", api_key="k", model="m-small", budget=Budget(), prices=PRICES,
        sdk=sdk, temperature=None,
    )  # fmt: skip
    completion = await client.complete([Message.user("hi")], json_schema={"type": "object"})
    assert completion.message.tool_calls[0].name == "t"
    kwargs = sdk.chat.completions.kwargs
    assert "temperature" not in kwargs
    assert kwargs["response_format"]["type"] == "json_schema"


def test_client_refuses_unpriced_model_at_start() -> None:
    with pytest.raises(UnknownModelPriceError):
        OpenAICompatibleClient(
            base_url="http://x", api_key="k", model="nope", budget=Budget(), prices=PRICES,
            sdk=stub_sdk("x"),
        )  # fmt: skip


async def test_client_checks_budget_before_calling() -> None:
    budget = Budget(BudgetLimits(max_usd=0.01))
    await budget.charge(0.0, "x")
    budget.spent_usd = 0.02
    client = OpenAICompatibleClient(
        base_url="http://x", api_key="k", model="m-small", budget=budget, prices=PRICES,
        sdk=stub_sdk("x"),
    )  # fmt: skip
    with pytest.raises(BudgetExceededError):
        await client.complete([Message.user("hi")])


async def test_fake_client_replays_steps() -> None:
    fake = FakeLLMClient(
        ["text", {"a": 1}, lambda msgs, tools: FakeLLMClient.tool_call("t", x=1)],
        cost_per_call=0.01,
    )
    assert (await fake.complete([Message.user("1")])).message.content == "text"
    assert (await fake.complete([Message.user("2")])).message.content == '{"a": 1}'
    third = await fake.complete([Message.user("3")])
    assert third.message.tool_calls[0].parsed_arguments() == {"x": 1}
    assert fake.budget.spent_usd == pytest.approx(0.03)
    with pytest.raises(AssertionError, match="ran out"):
        await fake.complete([Message.user("4")])


async def test_client_sends_reasoning_effort() -> None:
    sdk = stub_sdk("x")
    client = OpenAICompatibleClient(
        base_url="http://x", api_key="k", model="m-small", budget=Budget(), prices=PRICES,
        sdk=sdk, temperature=None, reasoning_effort="low",
    )  # fmt: skip
    await client.complete([Message.user("hi")])
    assert sdk.chat.completions.kwargs["reasoning_effort"] == "low"


def test_a_dead_connection_cannot_freeze_a_run_for_an_hour() -> None:
    from proofline.llm.client import CALL_TIMEOUT_S

    client = OpenAICompatibleClient(
        base_url="http://x", api_key="k", model="gpt-5-mini", budget=Budget()
    )
    assert client._sdk.timeout == CALL_TIMEOUT_S <= 180
