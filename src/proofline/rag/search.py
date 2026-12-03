"""Hybrid search: BM25 and vector similarity fused with reciprocal rank fusion.

BM25 finds exact identifiers (paths, field names, AC ids); vectors find
paraphrases ("restock" vs "returns its items to stock"). RRF combines ranks
without having to calibrate the two score scales.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from proofline.rag.keyword import KeywordIndex

if TYPE_CHECKING:
    from proofline.rag.chunks import Chunk
    from proofline.rag.embeddings import Embedder
    from proofline.rag.store import VectorStore

RRF_K = 60


def fuse(rankings: list[list[Chunk]], limit: int) -> list[tuple[float, Chunk]]:
    scores: dict[str, float] = {}
    by_id: dict[str, Chunk] = {}
    for ranking in rankings:
        for rank, chunk in enumerate(ranking, start=1):
            scores[chunk.id] = scores.get(chunk.id, 0.0) + 1.0 / (RRF_K + rank)
            by_id[chunk.id] = chunk
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(score, by_id[cid]) for cid, score in ordered[:limit]]


class HybridSearch:
    def __init__(
        self,
        chunks: list[Chunk],
        *,
        store: VectorStore | None = None,
        embedder: Embedder | None = None,
        index: str | None = None,
    ) -> None:
        self.keyword = KeywordIndex(chunks)
        self.store, self.embedder, self.index = store, embedder, index

    @property
    def semantic(self) -> bool:
        return self.store is not None and self.embedder is not None and self.index is not None

    async def search(
        self, query: str, limit: int = 5, kind: str | None = None
    ) -> list[tuple[float, Chunk]]:
        pool = limit * 3
        keyword = [c for _, c in self.keyword.search(query, pool * 2) if kind in (None, c.kind)]
        rankings = [keyword[:pool]]
        if self.semantic:
            assert self.store
            assert self.embedder
            assert self.index
            [vector] = await self.embedder.embed([query])
            rankings.append([c for _, c in await self.store.search(self.index, vector, pool, kind)])
        return fuse(rankings, limit)
