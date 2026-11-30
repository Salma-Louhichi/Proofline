"""Settings, read from PROOFLINE_* environment variables (or a .env file)."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROOFLINE_", env_file=".env", extra="ignore")

    runner_image: str = "proofline-runner:dev"
    sandbox_network: str = "proofline-sandbox"
    targets_file: Path = Path("targets.yaml")
    runs_dir: Path = Path("runs")
    docker_binary: str = "docker"
    sandbox_timeout_s: float = 600.0

    # Any OpenAI-compatible endpoint. Azure OpenAI: https://<resource>.openai.azure.com/openai/v1/
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: SecretStr = SecretStr("not-needed-for-ollama")
    llm_model: str = "ollama/qwen2.5-coder:7b"

    max_usd_per_run: float = 1.50
    max_minutes_per_run: float = 60.0
    max_tool_calls_per_turn: int = 40
    parallel_authors: int = 3
