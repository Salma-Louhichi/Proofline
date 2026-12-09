"""Build the repository, engine and worker from settings (CLI, API and worker share this)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from proofline.config import Settings
from proofline.domains import DomainVerifier
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.client import LLMClient, OpenAICompatibleClient
from proofline.orchestrator.engine import Engine, StdioToolServers
from proofline.orchestrator.worker import Worker
from proofline.rag.azure_search import AzureSearchStore
from proofline.rag.embeddings import OpenAIEmbedder
from proofline.rag.store import JsonFileStore, PgVectorStore, VectorStore
from proofline.runner.network import RunNetworks, docker_cli
from proofline.runner.sandbox import reap_containers
from proofline.storage.accounts import Accounts
from proofline.storage.migrate import upgrade_async
from proofline.storage.repo import Repository, make_engine
from proofline.telemetry import setup as setup_tracing
from proofline.web.oidc import OIDCClient, ProviderMetadata

if TYPE_CHECKING:
    from proofline.llm.budget import Budget


_REASONING_MODEL = re.compile(r"^(?:[\w.-]+/)?(?:gpt-5|o\d)", re.IGNORECASE)


def sampling(model: str, settings: Settings) -> tuple[float | None, str | None]:
    """Temperature and reasoning effort for `model`.

    A run can override the configured model, so the parameters follow the model
    actually used: reasoning models (gpt-5 family, o-series) reject a temperature,
    and the others reject a reasoning effort.
    """
    if _REASONING_MODEL.match(model):
        return None, settings.llm_reasoning_effort
    return settings.llm_temperature, None


def llm_factory(settings: Settings) -> Any:
    def build(budget: Budget, config: dict[str, Any]) -> LLMClient:
        temperature, effort = sampling(config["model"], settings)
        return OpenAICompatibleClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=config["model"],
            budget=budget,
            temperature=temperature,
            reasoning_effort=effort,
            max_output_tokens=settings.llm_max_output_tokens,
        )

    return build


@dataclass
class App:
    settings: Settings
    repo: Repository
    registry: TargetRegistry
    engine: Engine
    oidc: OIDCClient | None = None
    domains: DomainVerifier | None = field(default=None)

    def __post_init__(self) -> None:
        if self.domains is None:
            self.domains = DomainVerifier(allow_private=self.settings.allow_private_targets)

    @property
    def verifier(self) -> DomainVerifier:
        assert self.domains is not None  # set in __post_init__
        return self.domains

    @property
    def accounts(self) -> Accounts:
        return Accounts(self.repo)

    def worker(self, **kwargs: Any) -> Worker:
        async def reap(run_id: str) -> int:
            removed = await reap_containers(run_id, docker=self.settings.docker_binary)
            if self.engine.networks is not None:
                await self.engine.networks.remove(run_id)
            return removed

        async def schedule() -> list[str]:
            from proofline.retention import purge_if_due
            from proofline.scheduling import start_due

            started = await start_due(self)
            await purge_if_due(self)
            return started

        kwargs.setdefault("scheduler", schedule)
        return Worker(
            self.repo, self.engine, reaper=reap, lease_s=self.settings.worker_lease_s, **kwargs
        )

    async def close(self) -> None:
        await self.repo.engine.dispose()


async def build_app(settings: Settings | None = None, *, migrate: bool = True) -> App:
    settings = settings or Settings()
    setup_tracing(
        service="proofline",
        endpoint=settings.otel_endpoint,
        azure_connection_string=settings.applicationinsights_connection_string,
    )
    if settings.database_url.startswith("sqlite"):
        db_path = settings.database_url.split("///", 1)[-1]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    if migrate:
        await upgrade_async(settings.database_url)
    repo = Repository(make_engine(settings.database_url))
    registry = TargetRegistry.load(settings.targets_file)
    embedder: OpenAIEmbedder | None = None
    store: VectorStore | None = None
    embedding_env: dict[str, str] | None = None
    if (
        settings.embedding_model
        and settings.llm_api_key.get_secret_value() != "not-needed-for-ollama"
    ):
        embedder = OpenAIEmbedder(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=settings.embedding_model,
        )

        if settings.search_endpoint and settings.search_api_key:
            store = AzureSearchStore(
                settings.search_endpoint, settings.search_api_key.get_secret_value()
            )
        elif settings.database_url.startswith("postgresql"):
            store = PgVectorStore(repo.engine)
        else:
            store = JsonFileStore(settings.runs_dir.resolve() / "index")
        embedding_env = {
            "PROOFLINE_EMBEDDING_BASE_URL": settings.llm_base_url,
            "PROOFLINE_EMBEDDING_API_KEY": settings.llm_api_key.get_secret_value(),
            "PROOFLINE_EMBEDDING_MODEL": settings.embedding_model,
        }
    # Remote sandboxes (Azure Container Apps jobs) are isolated per job instead.
    per_run = settings.sandbox_per_run_network and settings.sandbox_backend == "docker"
    engine = Engine(
        repo=repo,
        registry=registry,
        settings=settings,
        runs_dir=settings.runs_dir,
        llm_factory=llm_factory(settings),
        servers=StdioToolServers(
            settings.targets_file,
            sandbox_network=settings.sandbox_network,
            playwright_mcp_image=settings.playwright_mcp_image,
            docker_binary=settings.docker_binary,
            approval_public_key=settings.approval_public_key,
            embedding=embedding_env,
            per_run_network=per_run,
        ),
        embedder=embedder,
        vector_store=store,
        networks=RunNetworks(
            shared_network=settings.sandbox_network,
            gateway_image=settings.gateway_image,
            allow_private=settings.allow_private_targets,
            docker=docker_cli(settings.docker_binary),
        )
        if per_run
        else None,
    )
    return App(settings, repo, registry, engine, oidc_client(settings))


def oidc_client(settings: Settings) -> OIDCClient | None:
    """Single sign-on if it is configured: code flow with a client secret, or pinned
    metadata (no secret, no call to the provider). Bad metadata stops the start."""
    if not settings.oidc_issuer or not settings.oidc_client_id:
        return None
    metadata = ProviderMetadata.parse(settings.oidc_metadata) if settings.oidc_metadata else None
    secret = settings.oidc_client_secret
    if metadata is None and secret is None:
        return None
    return OIDCClient(
        issuer=settings.oidc_issuer,
        client_id=settings.oidc_client_id,
        client_secret=secret.get_secret_value() if secret else "",
        trust_email=settings.oidc_trust_email,
        metadata=metadata,
    )
