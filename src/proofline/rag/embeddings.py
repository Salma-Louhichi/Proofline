"""Embedders: an OpenAI-compatible one (Azure OpenAI) and a deterministic local one."""

from __future__ import annotations

import hashlib
import math
from typing import TYPE_CHECKING, Protocol

from openai import AsyncOpenAI

from proofline.rag.keyword import tokens

if TYPE_CHECKING:
    from collections.abc import Sequence


class Embedder(Protocol):
    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


def normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class OpenAIEmbedder:
    def __init__(self, *, base_url: str, api_key: str, model: str, batch: int = 64) -> None:
        self.model = model
        self.batch = batch
        self._sdk = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=3, timeout=30.0)
        self.tokens_used = 0

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch):
            response = await self._sdk.embeddings.create(
                model=self.model, input=list(texts[start : start + self.batch])
            )
            self.tokens_used += response.usage.total_tokens if response.usage else 0
            vectors += [normalise(list(d.embedding)) for d in response.data]
        return vectors


class HashingEmbedder:
    """Bag-of-words hashed into a fixed space. Free and deterministic: used in tests
    and as an offline fallback; it captures shared words, not meaning."""

    model = "hashing-256"

    def __init__(self, dims: int = 256) -> None:
        self.dims = dims

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            vector = [0.0] * self.dims
            for token in tokens(text):
                h = int.from_bytes(hashlib.blake2b(token.encode(), digest_size=4).digest(), "big")
                vector[h % self.dims] += 1.0 if h & 1 else -1.0
            out.append(normalise(vector))
        return out
