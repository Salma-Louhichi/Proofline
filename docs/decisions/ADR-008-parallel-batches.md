# ADR-008: Parallel test batches are opt-in per target

Status: accepted · 2026-11-30

## Context

Suites grow with UI tests (a browser test takes about a second, an API test a
few milliseconds), so running batches in parallel matters. But generated tests
often isolate themselves through the application, for example ShopLite's
`POST /api/test/reset`, and two batches resetting one app at the same time
produce failures that look like bugs.

## Decision

- `runner-mcp`'s `run_tests` splits the suite by story folder and runs the
  folders in separate sandbox containers, at most `parallel_batches` at a time
  (an `asyncio.Semaphore`). Results are merged so test ids are identical to a
  single-batch run.
- `parallel_batches` is a property of the **target**, default 1, because only
  whoever owns the app knows whether tests can share it. ShopLite stays at 1.
- Where isolation is real, parallelism happens at the environment level: the
  benchmark already scores bug variants in parallel, each in its own app
  container.

## Consequences

- No flaky failures from shared state by default; a speed-up only where it is
  safe.
- A future option is one app instance per batch (as the benchmark does) for
  targets that can be started on demand.
