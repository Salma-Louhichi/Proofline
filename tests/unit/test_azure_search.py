from __future__ import annotations

import json
from typing import Any

import httpx

from proofline.rag.azure_search import AzureSearchStore, _key
from proofline.rag.chunks import Chunk


def store_with(log: list[tuple[str, str, Any]]) -> AzureSearchStore:
    docs: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body: Any = json.loads(request.content) if request.content else {}
        log.append((request.method, request.url.path, body))
        assert request.headers["api-key"] == "k"
        assert request.url.params["api-version"] == "2024-07-01"
        if request.url.path.endswith("/docs/$count"):
            return httpx.Response(200, text=str(len(docs))) if docs else httpx.Response(404)
        if request.url.path.endswith("/docs/index"):
            docs.extend(body["value"])
            return httpx.Response(200, json={})
        if request.url.path.endswith("/docs/search"):
            hits = [
                {
                    "@search.score": 0.9,
                    **{k: d[k] for k in ("chunk_id", "kind", "content", "vector")},
                }
                for d in docs
                if "filter" not in body or d["kind"] == "operation"
            ]
            return httpx.Response(200, json={"value": hits})
        return httpx.Response(201, json={})

    client = httpx.AsyncClient(
        base_url="https://s.search.windows.net",
        headers={"api-key": "k"},
        transport=httpx.MockTransport(handler),
    )
    return AzureSearchStore("https://s.search.windows.net", "k", http=client)


async def test_round_trip() -> None:
    log: list[tuple[str, str, Any]] = []
    store = store_with(log)
    assert not await store.exists("specs-1")
    chunks = [Chunk("POST /api/cart/items", "operation", "add"), Chunk("US-08", "story", "totals")]
    await store.upsert("specs-1", chunks, [[1.0, 0.0], [0.0, 1.0]])
    assert await store.exists("specs-1")
    put = next(entry for entry in log if entry[0] == "PUT")
    vector_field = put[2]["fields"][-1]
    assert vector_field["dimensions"] == 2
    assert vector_field["retrievable"] is True  # export() selects it
    hits = await store.search("specs-1", [1.0, 0.0], 3, kind="operation")
    assert [c.id for _, c in hits] == ["POST /api/cart/items"]
    search = [entry for entry in log if entry[1].endswith("/docs/search")][-1][2]
    assert search["filter"] == "kind eq 'operation'"
    assert search["vectorQueries"][0]["k"] == 3
    assert len(await store.export("specs-1")) == 2


def test_document_keys_are_url_safe() -> None:
    key = _key("POST /api/orders/{order_id}/cancel")
    assert all(ch.isalnum() or ch in "-_" for ch in key)
