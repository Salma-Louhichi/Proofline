# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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
