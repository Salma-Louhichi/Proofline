"""Azure AI Search as the vector store (cloud). Same interface as the file and
pgvector stores; uses the REST API (2024-07-01) with an admin key from Key Vault."""

from __future__ import annotations

import base64
from typing import Any

import httpx

from proofline.rag.chunks import Chunk
from proofline.rag.store import _check

API = "2024-07-01"


def _key(chunk_id: str) -> str:
    """Search document keys allow only URL-safe characters."""
    return base64.urlsafe_b64encode(chunk_id.encode()).decode().rstrip("=")


class AzureSearchStore:
    def __init__(self, endpoint: str, api_key: str, http: httpx.AsyncClient | None = None) -> None:
        self.http = http or httpx.AsyncClient(
            base_url=endpoint.rstrip("/"), headers={"api-key": api_key}, timeout=30
        )

    async def exists(self, index: str) -> bool:
        response = await self.http.get(
            f"/indexes/{_check(index)}/docs/$count", params={"api-version": API}
        )
        return response.status_code == 200 and int(response.text.strip("﻿") or 0) > 0

    async def _create(self, index: str, dims: int) -> None:
        schema: dict[str, Any] = {
            "name": index,
            "fields": [
                {"name": "key", "type": "Edm.String", "key": True},
                {"name": "chunk_id", "type": "Edm.String", "retrievable": True},
                {"name": "kind", "type": "Edm.String", "filterable": True},
                {"name": "content", "type": "Edm.String", "searchable": True},
                {
                    "name": "vector",
                    "type": "Collection(Edm.Single)",
                    "searchable": True,
                    # Vector fields are not retrievable by default; export() reads them
                    # back to hand specs-mcp a file copy of the index.
                    "retrievable": True,
                    "dimensions": dims,
                    "vectorSearchProfile": "default",
                },
            ],
            "vectorSearch": {
                "algorithms": [{"name": "hnsw", "kind": "hnsw"}],
                "profiles": [{"name": "default", "algorithm": "hnsw"}],
            },
        }
        response = await self.http.put(
            f"/indexes/{index}", params={"api-version": API}, json=schema
        )
        response.raise_for_status()

    async def upsert(self, index: str, chunks: list[Chunk], vectors: list[list[float]]) -> None:
        await self._create(_check(index), len(vectors[0]))
        docs = [
            {
                "@search.action": "mergeOrUpload",
                "key": _key(c.id),
                "chunk_id": c.id,
                "kind": c.kind,
                "content": c.text,
                "vector": v,
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        response = await self.http.post(
            f"/indexes/{index}/docs/index", params={"api-version": API}, json={"value": docs}
        )
        response.raise_for_status()

    async def search(
        self, index: str, vector: list[float], k: int = 5, kind: str | None = None
    ) -> list[tuple[float, Chunk]]:
        body: dict[str, Any] = {
            "select": "chunk_id,kind,content",
            "top": k,
            "vectorQueries": [{"kind": "vector", "vector": vector, "fields": "vector", "k": k}],
        }
        if kind:
            body["filter"] = f"kind eq '{kind.replace(chr(39), '')}'"
        response = await self.http.post(
            f"/indexes/{_check(index)}/docs/search", params={"api-version": API}, json=body
        )
        response.raise_for_status()
        return [
            (float(d["@search.score"]), Chunk(d["chunk_id"], d["kind"], d["content"]))
            for d in response.json()["value"]
        ]

    async def export(self, index: str) -> list[tuple[Chunk, list[float]]]:
        response = await self.http.post(
            f"/indexes/{_check(index)}/docs/search",
            params={"api-version": API},
            json={"search": "*", "top": 1000, "select": "chunk_id,kind,content,vector"},
        )
        response.raise_for_status()
        return [
            (Chunk(d["chunk_id"], d["kind"], d["content"]), d["vector"])
            for d in response.json()["value"]
        ]
