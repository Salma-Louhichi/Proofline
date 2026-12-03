"""Okapi BM25 over chunks: exact identifiers (paths, field names, AC ids) win here."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from proofline.rag.chunks import Chunk

_WORD = re.compile(r"[a-z0-9]+")


def tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


class KeywordIndex:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75) -> None:
        self.chunks = chunks
        self._docs = [Counter(tokens(c.id + " " + c.text)) for c in chunks]
        self._lengths = [sum(d.values()) for d in self._docs]
        self._avg = sum(self._lengths) / max(len(self._lengths), 1)
        df: Counter[str] = Counter()
        for doc in self._docs:
            df.update(doc.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, limit: int = 5) -> list[tuple[float, Chunk]]:
        terms = tokens(query)
        scored = []
        for chunk, doc, length in zip(self.chunks, self._docs, self._lengths, strict=True):
            score = 0.0
            for term in terms:
                freq = doc.get(term, 0)
                if freq:
                    norm = freq + self.k1 * (1 - self.b + self.b * length / self._avg)
                    score += self._idf[term] * freq * (self.k1 + 1) / norm
            if score > 0:
                scored.append((score, chunk))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return scored[:limit]
