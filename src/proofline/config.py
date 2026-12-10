"""Settings, read from PROOFLINE_* environment variables (or a .env file)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from proofline.runner.network import GATEWAY_IMAGE


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROOFLINE_", env_file=".env", extra="ignore")

    runner_image: str = "proofline-runner:dev"
    sandbox_network: str = "proofline-sandbox"  # shared: registered targets live here
    # Each run gets its own internal network (runner/network.py); off = the shared one.
    sandbox_per_run_network: bool = True
    gateway_image: str = GATEWAY_IMAGE  # forwards a run's network to its customer's host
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
    embedding_model: str | None = "text-embedding-3-small"

    # SQLite for local runs; PostgreSQL in docker compose and on Azure.
    database_url: str = "sqlite+aiosqlite:///runs/proofline.db"
    # Bearer token for the REST API. The API refuses every request until it is set.
    api_token: SecretStr | None = None
    # Sign-in. With an OpenID Connect provider (Entra ID, Auth0, ...) people sign in with
    # their work account; without one, the API token signs you in as an owner of the
    # default organization (local use). public_url builds the callback address.
    public_url: str | None = None
    session_secret: SecretStr | None = None  # signs the short-lived sign-in state cookie
    # Encrypts customers' test credentials at rest (32 bytes, base64); derived from
    # session_secret when unset. Changing either makes stored credentials unreadable.
    secrets_key: SecretStr | None = None
    oidc_issuer: str | None = None  # https://login.microsoftonline.com/<tenant>/v2.0
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_provider_name: str = "your identity provider"  # "Microsoft", "Auth0", ...
    oidc_trust_email: bool = False  # Entra ID: emails are managed by the tenant
    # Pinned provider metadata, JSON {"issuer", "authorization_endpoint", "jwks"}: the
    # server then never calls the provider (no internet egress); the ID token is posted
    # back through the browser. The deploy fetches it (ADR-015). No client secret needed.
    oidc_metadata: str | None = None
    # The most all customers together may spend on models in a calendar month: sign-up is
    # open, so this bounds what strangers can cost the operator. Unset: no ceiling.
    platform_monthly_usd: float | None = None
    token_sign_in: bool = True  # turn off in production once SSO works
    # Where customer data is stored, as shown to customers (Settings → Data, /security).
    data_region: str = "where this deployment runs"
    # Invitation emails over SMTP (any provider: SendGrid, Mailgun, Office 365, Gmail).
    # Without it, the app prepares the email for the inviter to send from their own mail.
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None  # "Proofline <noreply@example.com>"
    smtp_starttls: bool = True
    demo_notify_email: str | None = None  # where demo requests from the public site go
    # Stripe billing (billing.py): Payment Links per paid plan, the prices they sell
    # (to map subscriptions to plans), the customer portal, and the webhook's secret.
    stripe_link_team: str | None = None
    stripe_link_business: str | None = None
    stripe_price_team: str | None = None
    stripe_price_business: str | None = None
    stripe_portal_url: str | None = None
    stripe_webhook_secret: SecretStr | None = None
    # Projects (customer apps) may not point at private or link-local addresses.
    allow_private_targets: bool = False
    worker_lease_s: float = 30.0
    # Where generated tests run: local Docker, or Azure Container Apps Jobs (ADR-012).
    sandbox_backend: str = "docker"
    remote_sandbox_token: SecretStr | None = None  # runner-mcp → API, remote sandbox jobs
    api_internal_url: str | None = None  # how the remote runner reaches the API
    aca_job_id: str | None = None  # /subscriptions/.../providers/Microsoft.App/jobs/<name>
    # OTLP/HTTP endpoint for traces, e.g. http://localhost:4318 (Jaeger). Unset: no export.
    otel_endpoint: str | None = None
    # Azure AI Search for the RAG index (cloud); without it: pgvector or a JSON file.
    search_endpoint: str | None = None
    search_api_key: SecretStr | None = None
    # Azure Application Insights; when set, traces go there instead of OTLP.
    applicationinsights_connection_string: str | None = None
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
        "remote_sandbox_token",
        "api_internal_url",
        "aca_job_id",
        "search_endpoint",
        "search_api_key",
        "applicationinsights_connection_string",
        "public_url",
        "session_secret",
        "secrets_key",
        "oidc_issuer",
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_metadata",
        "smtp_host",
        "smtp_username",
        "smtp_password",
        "smtp_from",
        "demo_notify_email",
        "stripe_link_team",
        "stripe_link_business",
        "stripe_price_team",
        "stripe_price_business",
        "stripe_portal_url",
        "stripe_webhook_secret",
        mode="before",
    )
    @classmethod
    def _empty_means_unset(cls, value: Any) -> Any:
        return None if value == "" else value
