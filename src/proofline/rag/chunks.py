"""Chunking: one chunk per user story (with its criteria) and per API operation."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from proofline.specs import StorySet


@dataclass(frozen=True)
class Chunk:
    id: str  # "US-08" or "POST /api/cart/items"
    kind: str  # story | operation
    text: str


def build_chunks(stories: StorySet, operations: list[tuple[str, str]]) -> list[Chunk]:
    chunks = [Chunk(s.id, "story", stories.story_text(s.id)) for s in stories.stories]
    chunks += [Chunk(key, "operation", text) for key, text in operations]
    return chunks


def corpus_key(chunks: list[Chunk], model: str) -> str:
    """Index name: changes when any chunk or the embedding model changes."""
    digest = hashlib.sha256(model.encode())
    for chunk in chunks:
        digest.update(f"\x00{chunk.id}\x00{chunk.text}".encode())
    return f"specs-{digest.hexdigest()[:16]}"
