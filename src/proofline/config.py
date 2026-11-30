"""Settings, read from PROOFLINE_* environment variables (or a .env file)."""

from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROOFLINE_", env_file=".env", extra="ignore")

    runner_image: str = "proofline-runner:dev"
    sandbox_network: str = "proofline-sandbox"
    targets_file: Path = Path("targets.yaml")
    runs_dir: Path = Path("runs")
    docker_binary: str = "docker"
    sandbox_timeout_s: float = 600.0
