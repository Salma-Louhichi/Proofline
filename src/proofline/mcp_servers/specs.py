"""specs-mcp: search and read the user stories and the API contract.

Search is hybrid: BM25 plus vector similarity over an index the engine built
during INDEXING (exported to a JSON file), fused with reciprocal rank fusion.
Without an index it falls back to BM25 only.

Run as ``python -m proofline.mcp_servers.specs`` with PROOFLINE_MCP_STORIES and
PROOFLINE_MCP_OPENAPI set.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from proofline.rag.chunks import Chunk, build_chunks
from proofline.rag.embeddings import OpenAIEmbedder
from proofline.rag.keyword import KeywordIndex
from proofline.rag.search import HybridSearch
from proofline.rag.store import JsonFileStore
from proofline.specs import StorySet, load_openapi, openapi_operations

__all__ = ["Chunk", "KeywordIndex", "build_chunks", "build_server"]


def build_server(
    stories: StorySet, operations: list[tuple[str, str]], searcher: HybridSearch | None = None
) -> MCPServer:
    server = MCPServer(
        "proofline-specs",
        instructions="Requirements (user stories, acceptance criteria) and the API contract.",
        log_level="CRITICAL",
    )
    search = searcher or HybridSearch(build_chunks(stories, operations))

    @server.tool()
    async def search_specs(query: str, limit: int = 5) -> str:
        """Search user stories, acceptance criteria and API operations by keywords."""
        hits = await search.search(query, max(1, min(limit, 10)))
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
    env = os.environ
    stories = StorySet.load(Path(env["PROOFLINE_MCP_STORIES"]))
    operations = openapi_operations(load_openapi(Path(env["PROOFLINE_MCP_OPENAPI"])))
    searcher = None
    index_file = env.get("PROOFLINE_MCP_INDEX_FILE")
    if index_file and env.get("PROOFLINE_EMBEDDING_API_KEY"):
        # Semantic search needs query embeddings: this process gets an embeddings key only.
        path = Path(index_file)
        searcher = HybridSearch(
            build_chunks(stories, operations),
            store=JsonFileStore(path.parent),
            embedder=OpenAIEmbedder(
                base_url=env["PROOFLINE_EMBEDDING_BASE_URL"],
                api_key=env["PROOFLINE_EMBEDDING_API_KEY"],
                model=env["PROOFLINE_EMBEDDING_MODEL"],
            ),
            index=path.stem,
        )
    asyncio.run(build_server(stories, operations, searcher).run_stdio_async())


if __name__ == "__main__":  # pragma: no cover
    main()
