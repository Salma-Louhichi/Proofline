"""Settings, read from PROOFLINE_* environment variables (or a .env file)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROOFLINE_", env_file=".env", extra="ignore")

    runner_image: str = "proofline-runner:dev"
    sandbox_network: str = "proofline-sandbox"
    targets_file: Path = Path("targets.yaml")
    runs_dir: Path = Path("runs")
    docker_binary: str = "docker"
    sandbox_timeout_s: float = 600.0
    # Microsoft's Playwright MCP server, pinned by digest; started per exploration.
    playwright_mcp_image: str = (
        "mcr.microsoft.com/playwright/mcp@sha256:"
        "2dfc17e08e8db54678ec965ce9ffb4100be0aa68135774d761bac9035ceb6668"
    )

    # Any OpenAI-compatible endpoint. Azure OpenAI: https://<resource>.openai.azure.com/openai/v1/
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: SecretStr = SecretStr("not-needed-for-ollama")
    llm_model: str = "ollama/qwen2.5-coder:7b"
    # Reasoning models (gpt-5 family, o-series) reject a temperature; leave it unset for them.
    llm_temperature: float | None = None
    llm_reasoning_effort: str | None = "low"
    llm_max_output_tokens: int = 16_000
    embedding_model: str = "text-embedding-3-small"

    # SQLite for local runs; PostgreSQL in docker compose and on Azure.
    database_url: str = "sqlite+aiosqlite:///runs/proofline.db"
    # Bearer token for the REST API. The API refuses every request until it is set.
    api_token: SecretStr | None = None
    worker_lease_s: float = 30.0
    # Ed25519 keys for approval tokens (`proofline keys generate`). The API signs with
    # the private key; tracker-mcp verifies with the public key (ADR-009).
    approval_private_key: SecretStr | None = None
    approval_public_key: str | None = None

    max_usd_per_run: float = 1.50
    max_minutes_per_run: float = 60.0
    max_tool_calls_per_turn: int = 40
    parallel_authors: int = 3

    @field_validator(
        "llm_temperature",
        "llm_reasoning_effort",
        "api_token",
        "approval_private_key",
        "approval_public_key",
        mode="before",
    )
    @classmethod
    def _empty_means_unset(cls, value: Any) -> Any:
        return None if value == "" else value
