"""specs-mcp: search and read the user stories and the API contract.

Search is keyword-based (BM25 over story and operation chunks) for now; week 6
swaps in embeddings (pgvector locally, Azure AI Search in the cloud) behind
the same tools.

Run as ``python -m proofline.mcp_servers.specs`` with PROOFLINE_MCP_STORIES and
PROOFLINE_MCP_OPENAPI set.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from proofline.specs import StorySet, load_openapi, openapi_operations

_WORD = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text.lower())


@dataclass(frozen=True)
class Chunk:
    id: str
    kind: str  # story | operation
    text: str


class KeywordIndex:
    """Okapi BM25 over chunks. Small, deterministic and dependency-free."""

    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75) -> None:
        self.chunks = chunks
        self._docs = [Counter(_tokens(c.id + " " + c.text)) for c in chunks]
        self._lengths = [sum(d.values()) for d in self._docs]
        self._avg = sum(self._lengths) / max(len(self._lengths), 1)
        df: Counter[str] = Counter()
        for doc in self._docs:
            df.update(doc.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, limit: int = 5) -> list[tuple[float, Chunk]]:
        terms = _tokens(query)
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


def build_chunks(stories: StorySet, operations: list[tuple[str, str]]) -> list[Chunk]:
    chunks = [Chunk(s.id, "story", stories.story_text(s.id)) for s in stories.stories]
    chunks += [Chunk(key, "operation", text) for key, text in operations]
    return chunks


def build_server(stories: StorySet, operations: list[tuple[str, str]]) -> MCPServer:
    server = MCPServer(
        "proofline-specs",
        instructions="Requirements (user stories, acceptance criteria) and the API contract.",
        log_level="CRITICAL",
    )
    index = KeywordIndex(build_chunks(stories, operations))

    @server.tool()
    async def search_specs(query: str, limit: int = 5) -> str:
        """Search user stories, acceptance criteria and API operations by keywords."""
        hits = index.search(query, max(1, min(limit, 10)))
        if not hits:
            return "no matches"
        return "\n\n".join(f"[{c.kind} {c.id}]\n{c.text}" for _, c in hits)

    @server.tool()
    async def get_story(story_id: str) -> str:
        """A user story with all its acceptance criteria, e.g. get_story("US-08")."""
        try:
            return stories.story_text(story_id.upper())
        except KeyError as exc:
            known = ", ".join(s.id for s in stories.stories)
            raise ToolError(f"unknown story {story_id!r}; known: {known}") from exc

    @server.tool()
    async def get_openapi(path_prefix: str = "") -> str:
        """API operations whose path starts with path_prefix (all when empty)."""
        blocks = [text for key, text in operations if key.split(" ", 1)[1].startswith(path_prefix)]
        return "\n\n".join(blocks) if blocks else f"no operations under {path_prefix!r}"

    return server


def main() -> None:  # pragma: no cover - exercised through the stdio integration test
    stories = StorySet.load(Path(os.environ["PROOFLINE_MCP_STORIES"]))
    operations = openapi_operations(load_openapi(Path(os.environ["PROOFLINE_MCP_OPENAPI"])))
    asyncio.run(build_server(stories, operations).run_stdio_async())


if __name__ == "__main__":  # pragma: no cover
    main()
