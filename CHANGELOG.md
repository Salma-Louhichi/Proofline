# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-11-30

The MVP: API tests generated from user stories, run in the sandbox, reported
with cost. gpt-5-mini found 8 of 8 seeded bugs for $0.09 per run.

### Added

- LLM layer: one client for any OpenAI-compatible endpoint (Azure OpenAI v1,
  OpenAI, Ollama), price table from the Azure Retail Prices API that fails
  closed on unknown models, per-run budget (dollars, time, tool calls per turn)
  with cost per agent, secret redaction, and a scripted fake client for tests.
- Agent loop with tool calls, validated Pydantic outputs and bounded retries.
- Test Planner (prompt `planner.v1`) and Test Author (`author.v1`); the Author
  can collect its tests in the sandbox but never sees pass or fail (ADR-004).
- `proofline run`: plan, author per story in parallel, execute, Markdown report
  with failures, requirement coverage and cost.
- `proofline bench score`: replay a generated suite against the clean app and
  every seeded bug in fresh containers.
- Azure OpenAI in France Central with gpt-5-mini, gpt-4.1-mini and
  text-embedding-3-small; $20 monthly budget alert (docs/azure.md).
- Docs: results, ADR-004, Azure setup.

## [0.0.1] - 2026-11-30

### Added

- ShopLite benchmark app: FastAPI REST API and server-rendered UI (accounts,
  catalogue, cart with discount codes, checkout, orders, admin), 12 user stories
  with 37 acceptance criteria, exported OpenAPI spec, 55 tests.
- 8 seeded bugs as patches with oracle tests; `proofline bench check` proves each
  is detectable, and `proofline bench branches` generates `bug/*` branches.
- Sandboxed runner image and `proofline sandbox run`: hardened container on an
  internal network, `proofline_sandbox` pytest plugin (network guard, read-only
  mode, `target_url` and `api` fixtures), hardened JUnit parsing, timeouts and
  cancellation.
- Guardrails: registered targets with a write policy; write scope for
  generated files.
- Tooling: uv, ruff, mypy `--strict`, pytest with an 85% coverage gate,
  pre-commit, GitHub Actions CI, pip-audit, gitleaks.
- Docs: PRD, security model, roadmap, ADR-001 to ADR-003.

[Unreleased]: https://github.com/Salma-Louhichi/proofline/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.1.0
