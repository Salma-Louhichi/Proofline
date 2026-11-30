# ADR-001: Python 3.12, uv, ruff and mypy --strict

Status: accepted · 2026-11-30

## Context

Proofline is async-heavy (parallel test batches, LLM calls, MCP tool servers) and
its outputs are structured (test plans, verdicts, bug reports). The main
libraries (MCP Python SDK, Playwright, OpenTelemetry, FastAPI, Pydantic) are
first-class in Python. It is maintained by one person, so the toolchain has to
catch mistakes cheaply.

## Decision

- Python 3.12 (3.13 and later are fine locally; 3.12 is the floor and the version
  in containers, because it is the newest version every dependency supports well).
- `uv` for environments and the lock file (`uv.lock`), with dependency groups
  for dev tooling and the ShopLite app.
- `ruff` for linting and formatting with a wide rule set, including `S`
  (bandit), `ASYNC` and `TC`.
- `mypy --strict` on the package, ShopLite and the tests, with the Pydantic plugin.
- Pydantic v2 models at every boundary (config, targets, results, agent outputs).
- Container dependencies compiled with hashes (`uv pip compile --generate-hashes`)
  and installed with `--require-hashes`.

## Consequences

- One lock file and one command (`uv sync`) reproduce the environment, locally
  and in CI.
- Strict typing costs a few `cast`s and `type: ignore[...]` comments where
  libraries are dynamic (socket monkeypatching, FastAPI app state). Each one is
  narrow and has a code.
- The distribution is called `proofline-qa` because `proofline` is taken on PyPI;
  the import name and the CLI are still `proofline`.
