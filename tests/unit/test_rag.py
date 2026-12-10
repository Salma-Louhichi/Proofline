from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from fakes import PLAN, FakeSandbox, ScriptedLLM, author, new_run
from proofline.guardrails.targets import TargetRegistry
from proofline.llm.types import Message, ToolSpec
from proofline.orchestrator.engine import Engine
from proofline.orchestrator.states import RunState
from proofline.rag.chunks import Chunk, build_chunks, corpus_key
from proofline.rag.embeddings import HashingEmbedder
from proofline.rag.search import HybridSearch, fuse
from proofline.rag.store import JsonFileStore
from proofline.specs import StorySet, load_openapi, openapi_operations
from proofline.storage.repo import Repository, make_engine


@pytest.fixture
def chunks(repo_root: Path) -> list[Chunk]:
    stories = StorySet.load(repo_root / "benchmark/shoplite/stories.yaml")
    ops = openapi_operations(load_openapi(repo_root / "benchmark/shoplite/openapi.json"))
    return build_chunks(stories, ops)


def test_chunks_cover_stories_and_operations(chunks: list[Chunk]) -> None:
    kinds = [c.kind for c in chunks]
    assert kinds.count("story") == 12
    assert kinds.count("operation") >= 14
    assert corpus_key(chunks, "m") == corpus_key(list(chunks), "m")
    assert corpus_key(chunks, "m") != corpus_key(chunks, "other-model")
    assert corpus_key(chunks[:-1], "m") != corpus_key(chunks, "m")


async def test_hashing_embedder_is_normalised_and_deterministic() -> None:
    e = HashingEmbedder(dims=64)
    [a, b] = await e.embed(["discount code rounding", "discount code rounding"])
    assert a == b
    assert sum(v * v for v in a) == pytest.approx(1.0)


async def test_file_store_round_trip_and_search(tmp_path: Path, chunks: list[Chunk]) -> None:
    store, embedder = JsonFileStore(tmp_path), HashingEmbedder()
    vectors = await embedder.embed([c.text for c in chunks])
    assert not await store.exists("idx")
    await store.upsert("idx", chunks, vectors)
    assert await store.exists("idx")
    [query] = await embedder.embed(["cancel order restock"])
    hits = await store.search("idx", query, 3, kind="operation")
    assert all(c.kind == "operation" for _, c in hits)
    assert len(await store.export("idx")) == len(chunks)
    with pytest.raises(ValueError, match="bad index"):
        await store.exists("../escape")


def test_reciprocal_rank_fusion_rewards_agreement() -> None:
    a, b, c = Chunk("A", "story", ""), Chunk("B", "story", ""), Chunk("C", "story", "")
    fused = fuse([[a, b, c], [b, a]], limit=3)
    assert [ch.id for _, ch in fused][:2] in (["A", "B"], ["B", "A"])
    assert fused[-1][1].id == "C"


async def test_hybrid_search_uses_both_rankings(tmp_path: Path, chunks: list[Chunk]) -> None:
    store, embedder = JsonFileStore(tmp_path), HashingEmbedder()
    await store.upsert("idx", chunks, await embedder.embed([c.text for c in chunks]))
    hybrid = HybridSearch(chunks, store=store, embedder=embedder, index="idx")
    keyword_only = HybridSearch(chunks)
    assert hybrid.semantic
    assert not keyword_only.semantic
    hits = await hybrid.search("apply a discount code to the cart", 5, kind="operation")
    assert "POST /api/cart/discount" in [c.id for _, c in hits]


# -- the INDEXING step and spec context modes --------------------------------------


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Repository]:
    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


def rag_engine(repo: Repository, registry: TargetRegistry, tmp_path: Path, llm: Any) -> Engine:
    from fakes import InProcessServers

    return Engine(
        repo=repo,
        registry=registry,
        runs_dir=tmp_path / "runs",
        llm_factory=llm,
        servers=InProcessServers(FakeSandbox()),
        embedder=HashingEmbedder(),
        vector_store=JsonFileStore(tmp_path / "vectors"),
    )


API_ONLY = {"cases": [c for c in PLAN["cases"] if c["type"] == "api"]}


async def test_indexing_is_cached_and_feeds_the_author(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    prompts: list[str] = []

    def spy(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Any:
        prompts.append(messages[1].content or "")
        return author(messages, tools)

    llm = ScriptedLLM([API_ONLY, *[spy] * 8])
    first = await new_run(repo, registry)
    run = await rag_engine(repo, registry, tmp_path, llm).drive(first)
    assert run.state == RunState.COMPLETED
    assert run.config["spec_context"] == "rag"
    assert Path(run.config["index_file"]).is_file()
    indexing = next(e for e in await repo.events(first) if e.to_state == "planning")
    assert indexing.detail["indexed"]
    assert not indexing.detail["cached"]
    author_prompt = next(p for p in prompts if 'label="user story"' in p)
    openapi_part = author_prompt.split('<data label="openapi">')[1].split("</data>")[0]
    assert (
        openapi_part.count("\n\n") <= 8
    )  # the 8 found, plus the reset endpoint the test data names

    second = await new_run(repo, registry)
    await rag_engine(repo, registry, tmp_path, ScriptedLLM([API_ONLY, *[author] * 8])).drive(second)
    cached = next(e for e in await repo.events(second) if e.to_state == "planning")
    assert cached.detail["cached"]


async def test_no_rag_ablation_gives_the_author_only_the_story(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    seen: list[tuple[str, set[str]]] = []

    def spy(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Any:
        seen.append((messages[1].content or "", {t.name for t in tools}))
        return author(messages, tools)

    def plan_spy(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Any:
        seen.append((messages[1].content or "", set()))
        return json.dumps(API_ONLY)

    run_id = await new_run(repo, registry, spec_context="none")
    llm = ScriptedLLM([plan_spy, *[spy] * 8])
    run = await rag_engine(repo, registry, tmp_path, llm).drive(run_id)
    assert run.state == RunState.COMPLETED
    assert "index" not in run.config
    planner_prompt = seen[0][0]
    assert '<data label="openapi">\n\n</data>' in planner_prompt
    prompt, tools = next(s for s in seen if 'label="user story"' in s[0])
    assert "(not provided)" in prompt
    assert tools == {"write_test", "check_tests"}


async def test_without_an_embedder_rag_falls_back_to_full_context(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    from fakes import make_engine_for

    registry = TargetRegistry.load(repo_root / "targets.yaml")
    run_id = await new_run(repo, registry)
    engine = make_engine_for(
        repo, registry, tmp_path, ScriptedLLM([API_ONLY, *[author] * 8]), FakeSandbox()
    )
    run = await engine.drive(run_id)
    assert run.config["spec_context"] == "full"
    event = next(e for e in await repo.events(run_id) if e.to_state == "planning")
    assert event.detail["reason"] == "no embedding model configured"


class LaggingStore(JsonFileStore):
    """Like Azure AI Search: documents indexed a moment ago are not returned yet."""

    async def export(self, index: str) -> list[tuple[Chunk, list[float]]]:
        return []


async def test_fresh_index_is_exported_without_reading_it_back(
    repo: Repository, repo_root: Path, tmp_path: Path
) -> None:
    registry = TargetRegistry.load(repo_root / "targets.yaml")
    engine = rag_engine(repo, registry, tmp_path, ScriptedLLM([API_ONLY, *[author] * 8]))
    engine.vector_store = LaggingStore(tmp_path / "lagging")
    run = await engine.drive(await new_run(repo, registry))
    assert run.state == RunState.COMPLETED
    assert json.loads(Path(run.config["index_file"]).read_text())
