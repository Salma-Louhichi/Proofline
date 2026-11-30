"""Build the repository, engine and worker from settings (CLI, API and worker share this)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from proofline.config import Settings
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.client import LLMClient, OpenAICompatibleClient
from proofline.orchestrator.engine import Engine, StdioToolServers
from proofline.orchestrator.worker import Worker
from proofline.runner.sandbox import reap_containers
from proofline.storage.migrate import upgrade_async
from proofline.storage.repo import Repository, make_engine

if TYPE_CHECKING:
    from proofline.llm.budget import Budget


def llm_factory(settings: Settings) -> Any:
    def build(budget: Budget, config: dict[str, Any]) -> LLMClient:
        return OpenAICompatibleClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            model=config["model"],
            budget=budget,
            temperature=settings.llm_temperature,
            reasoning_effort=settings.llm_reasoning_effort,
            max_output_tokens=settings.llm_max_output_tokens,
        )

    return build


@dataclass
class App:
    settings: Settings
    repo: Repository
    registry: TargetRegistry
    engine: Engine

    def worker(self, **kwargs: Any) -> Worker:
        async def reap(run_id: str) -> int:
            return await reap_containers(run_id, docker=self.settings.docker_binary)

        return Worker(
            self.repo, self.engine, reaper=reap, lease_s=self.settings.worker_lease_s, **kwargs
        )

    async def close(self) -> None:
        await self.repo.engine.dispose()


async def build_app(settings: Settings | None = None, *, migrate: bool = True) -> App:
    settings = settings or Settings()
    if settings.database_url.startswith("sqlite"):
        db_path = settings.database_url.split("///", 1)[-1]
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    if migrate:
        await upgrade_async(settings.database_url)
    repo = Repository(make_engine(settings.database_url))
    registry = TargetRegistry.load(settings.targets_file)
    engine = Engine(
        repo=repo,
        registry=registry,
        runs_dir=settings.runs_dir,
        llm_factory=llm_factory(settings),
        servers=StdioToolServers(
            settings.targets_file,
            sandbox_network=settings.sandbox_network,
            playwright_mcp_image=settings.playwright_mcp_image,
            docker_binary=settings.docker_binary,
            approval_public_key=settings.approval_public_key,
        ),
    )
    return App(settings, repo, registry, engine)
