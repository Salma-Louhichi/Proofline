# ADR-011: Hybrid retrieval over requirements, with one interface and three stores

Status: accepted · 2026-11-30

## Context

Agents need the parts of the requirements and the API contract that matter for
the story at hand. Inlining the whole contract works for a small app and stops
working for a large one (cost, and attention diluted over irrelevant
endpoints). Pure keyword search misses paraphrases ("restock" vs "returns its
items to stock"); pure vector search misses exact identifiers
(`/api/cart/items`, `AC-08.3`, `discount_cents`).

## Decision

- **Chunks**: one per user story (with its acceptance criteria) and one per API
  operation. Small corpora do not need finer splitting, and each chunk is a
  unit an agent can cite.
- **Hybrid search**: BM25 and cosine similarity, fused with reciprocal rank
  fusion (k = 60), so the two score scales never need calibrating.
- **INDEXING state**: embeddings (Azure OpenAI `text-embedding-3-small`) are
  computed once per corpus, keyed by a hash of every chunk and the model name,
  and reused by later runs. Their cost is recorded like any other LLM cost.
- **One `VectorStore` interface, three backends**: a JSON file (local CLI,
  tests), pgvector in the same PostgreSQL (docker compose), Azure AI Search
  (cloud). `specs-mcp` always reads a JSON export, so the tool process never
  gets database credentials; it holds only an embeddings key for query vectors.
- **Use in agents**: the Test Author receives the operations retrieved for its
  story (8 at most) instead of the whole contract, plus `search_specs` for
  anything else. `spec_context` (`rag`, `full`, `none`) makes this an
  ablation: `none` gives the Author nothing but the story.

## Consequences

- Prompt size per story stops growing with the size of the API.
- Retrieval quality is measured, not assumed, through the ablations.
- A missing embedding deployment degrades to `full` context (recorded as an
  event), not to a failure.
