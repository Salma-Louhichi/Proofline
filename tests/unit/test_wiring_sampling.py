import pytest

from proofline.config import Settings
from proofline.wiring import sampling


@pytest.mark.parametrize("model", ["gpt-5-mini", "gpt-5", "o4-mini", "azure/gpt-5-mini", "O3"])
def test_reasoning_models_get_an_effort_and_no_temperature(model: str) -> None:
    settings = Settings(llm_temperature=0.0, llm_reasoning_effort="low")
    assert sampling(model, settings) == (None, "low")


@pytest.mark.parametrize("model", ["gpt-4.1-mini", "gpt-4o", "ollama/qwen2.5-coder:7b"])
def test_other_models_get_a_temperature_and_no_effort(model: str) -> None:
    settings = Settings(llm_temperature=0.0, llm_reasoning_effort="low")
    assert sampling(model, settings) == (0.0, None)
