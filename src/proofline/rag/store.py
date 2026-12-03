"""Vector stores. Same interface, three backends: a JSON file (local, tests),
pgvector (docker compose, PostgreSQL) and Azure AI Search (cloud, see azure_search.py)."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Protocol

from sqlalchemy import text

from proofline.rag.chunks import Chunk

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.ext.asyncio import AsyncEngine

_INDEX = re.compile(r"^[a-z0-9-]{1,64}$")


def _check(index: str) -> str:
    if not _INDEX.match(index):
        raise ValueError(f"bad index name {index!r}")
    return index


_SEARCH_ALL = text(
    "SELECT chunk_id, kind, content, 1 - (embedding <=> CAST(:v AS vector)) AS score"
    " FROM spec_chunks WHERE index_name = :i"
    " ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k"
)
_SEARCH_KIND = text(
    "SELECT chunk_id, kind, content, 1 - (embedding <=> CAST(:v AS vector)) AS score"
    " FROM spec_chunks WHERE index_name = :i AND kind = :kind"
    " ORDER BY embedding <=> CAST(:v AS vector) LIMIT :k"
)


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


class VectorStore(Protocol):
    async def exists(self, index: str) -> bool: ...

    async def upsert(self, index: str, chunks: list[Chunk], vectors: list[list[float]]) -> None: ...

    async def search(
        self, index: str, vector: list[float], k: int = 5, kind: str | None = None
    ) -> list[tuple[float, Chunk]]: ...

    async def export(self, index: str) -> list[tuple[Chunk, list[float]]]: ...


class JsonFileStore:
    """One JSON file per index; cosine similarity in Python (vectors are normalised)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def path(self, index: str) -> Path:
        return self.folder / f"{_check(index)}.json"

    async def exists(self, index: str) -> bool:
        return self.path(index).is_file()

    async def upsert(self, index: str, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        rows = [
            {"id": c.id, "kind": c.kind, "text": c.text, "vector": v}
            for c, v in zip(chunks, vectors, strict=True)
        ]
        tmp = self.path(index).with_suffix(".tmp")
        tmp.write_text(json.dumps(rows), encoding="utf-8")
        tmp.replace(self.path(index))

    async def export(self, index: str) -> list[tuple[Chunk, list[float]]]:
        rows = json.loads(self.path(index).read_text(encoding="utf-8"))
        return [(Chunk(r["id"], r["kind"], r["text"]), r["vector"]) for r in rows]

    async def search(
        self, index: str, vector: list[float], k: int = 5, kind: str | None = None
    ) -> list[tuple[float, Chunk]]:
        scored = [
            (dot(vector, v), c)
            for c, v in await self.export(index)
            if kind is None or c.kind == kind
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return scored[:k]


class PgVectorStore:
    """pgvector in the same PostgreSQL as runs. The table is managed here (not by
    Alembic) because its column type depends on the embedding size."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def _ensure(self, dims: int) -> None:
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS spec_chunks ("
                    " index_name text NOT NULL, chunk_id text NOT NULL, kind text NOT NULL,"
                    f" content text NOT NULL, embedding vector({int(dims)}) NOT NULL,"
                    " PRIMARY KEY (index_name, chunk_id))"
                )
            )

    async def exists(self, index: str) -> bool:
        async with self.engine.connect() as conn:
            table = await conn.scalar(text("SELECT to_regclass('spec_chunks')"))
            if table is None:
                return False
            count = await conn.scalar(
                text("SELECT count(*) FROM spec_chunks WHERE index_name = :i"), {"i": _check(index)}
            )
        return bool(count)

    async def upsert(self, index: str, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        await self._ensure(len(vectors[0]))
        async with self.engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM spec_chunks WHERE index_name = :i"), {"i": _check(index)}
            )
            for chunk, vector in zip(chunks, vectors, strict=True):
                await conn.execute(
                    text("INSERT INTO spec_chunks VALUES (:i, :c, :k, :t, CAST(:v AS vector))"),
                    {
                        "i": index,
                        "c": chunk.id,
                        "k": chunk.kind,
                        "t": chunk.text,
                        "v": json.dumps(vector),
                    },
                )

    async def export(self, index: str) -> list[tuple[Chunk, list[float]]]:
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT chunk_id, kind, content, embedding::text FROM spec_chunks"
                    " WHERE index_name = :i ORDER BY chunk_id"
                ),
                {"i": _check(index)},
            )
            return [(Chunk(r[0], r[1], r[2]), json.loads(r[3])) for r in rows]

    async def search(
        self, index: str, vector: list[float], k: int = 5, kind: str | None = None
    ) -> list[tuple[float, Chunk]]:
        query = _SEARCH_KIND if kind else _SEARCH_ALL
        async with self.engine.connect() as conn:
            rows = await conn.execute(
                query, {"v": json.dumps(vector), "i": _check(index), "k": k, "kind": kind}
            )
            return [(float(r[3]), Chunk(r[0], r[1], r[2])) for r in rows]
