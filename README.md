# Proofline

[![ci](https://github.com/Salma-Louhichi/proofline/actions/workflows/ci.yml/badge.svg)](https://github.com/Salma-Louhichi/proofline/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.12-blue)
![types](https://img.shields.io/badge/mypy-strict-informational)
![license](https://img.shields.io/badge/license-MIT-green)

**QA agents that prove what they find.** Proofline takes a web application, its
user stories and its OpenAPI spec. It plans the tests, writes and runs API and UI
tests in a sandbox, triages the failures and drafts bug reports, then waits for a
human to approve before anything is filed or merged.

> **Status: week 1 of 9, foundations.** The benchmark app, the seeded bugs and
> the sandboxed runner work and are tested. The agents arrive in week 2 (v0.1.0,
> 14 December 2026). See the [roadmap](docs/roadmap.md). The results table below
> fills in as the benchmark runs; no number in this README is a guess.

## How it works

```mermaid
flowchart LR
    S[User stories<br/>+ OpenAPI] --> P[Test Planner]
    P -->|gate 1: plan review| A[Test Author]
    E[Explorer<br/>Playwright MCP] --> A
    A --> R[[Sandboxed runner]]
    R -->|failures| T{Triage<br/>reruns in Python first}
    T -->|test bug| A
    T -->|product bug| B[Bug Reporter]
    T -->|low confidence| H[Human queue]
    B -->|gate 2: approval| G[GitHub issue<br/>+ test PR]
```

1. **Plan**: one or more test cases per acceptance criterion, ranked by risk.
2. **Explore**: a browser agent maps pages, forms and accessible names.
3. **Write**: pytest + httpx API tests, Playwright UI tests with page objects.
4. **Run**: in a throwaway container that can reach the app under test and
   nothing else.
5. **Triage**: a failure is rerun up to 3 times in plain Python before any model
   sees it, so flakiness is measured, not guessed. Test bugs go back for repair;
   product bugs become reports with evidence and the requirement they violate.
6. **Approve**: no issue is filed and no PR is opened without a human click.

Anything that code can decide (did it pass, is it flaky, did the app respond) is
decided by code, not by a model.

## Results

Proofline is scored on [ShopLite](benchmark/shoplite), a small shop with
[seeded bugs](benchmark/bugs.yaml), so the right answer is known. Each seeded
bug is proven detectable by ShopLite's own tests in CI (`proofline bench check`).

| Configuration | Bugs found | False reports | Triage accuracy | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| Full Proofline | – | – | – | – | – | – |
| Schemathesis baseline (no LLM) | – | – | – | – | – | – |

Ablations (no RAG, no Explorer, no repair loop, cheaper model) are added in week 8.

## Quickstart

Requirements: Docker and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Salma-Louhichi/proofline && cd proofline
uv sync && make up         # builds images, starts ShopLite on http://localhost:8000
make smoke                 # runs examples/shoplite_smoke in the sandbox
```

```text
$ uv run proofline sandbox run examples/shoplite_smoke --target shoplite
 test_smoke::test_health                        passed
 test_smoke::test_catalogue_has_seed_products   passed
 test_smoke::test_discount_rounds_half_up       passed
 test_smoke::test_the_internet_is_out_of_reach  passed
4 passed, 0 failed, 0 errors, 0 skipped in 1.8s · network violations: 1
```

The one network violation is the last test checking that `example.com` is
unreachable from the sandbox.

Other commands:

```bash
uv run proofline bench bugs     # list seeded bugs
uv run proofline bench check    # prove each one is caught by ShopLite's own tests
uv run proofline targets list   # registered targets and their write policy
make help                       # lint, test, test-docker, audit, ...
```

## Security guardrails

A QA agent reads untrusted pages and runs generated code, so guardrails are built
in from the first week, and each one has a test. Full model:
[docs/security.md](docs/security.md).

- **Sandbox**: non-root, read-only filesystem, all capabilities dropped,
  2 CPU / 2 GB / 256 processes, `noexec` tmpfs, killed on timeout, removed after use.
- **Network allowlist, two layers**: an `internal` Docker network that holds only
  the app under test (no route out, even for raw sockets), plus a pytest plugin
  that fails and logs any lookup or connection outside the target's host and port.
- **Registered targets only**: targets have an owner and a base URL; anything not
  marked `test_env: true` is read-only (GET, HEAD and OPTIONS only).
- **Write scope**: generated files stay inside `generated_tests/`, with no
  `..`, no symlinks, and no `conftest.py` that could switch the guard off.
- **Untrusted reports**: JUnit XML is parsed with `defusedxml`, with size caps.
- **Supply chain**: images pinned by digest, container dependencies pinned with
  hashes, `pip-audit` and `gitleaks` in CI.

Planned: prompt-injection trap app, budgets and kill switch, signed approval
tokens, Key Vault, OIDC deployment.

## Repository layout

```text
src/proofline/
  runner/        sandbox launcher, pytest guard plugin, JUnit parsing
  guardrails/    targets and write scope
  bench/         seeded-bug catalogue and checks
  cli.py
benchmark/
  shoplite/      the target app: FastAPI API + web UI, stories.yaml, openapi.json, tests
  bugs.yaml      the answer key (agents never see it)
  bugs/          one patch per seeded bug
runner/          Dockerfile for the sandboxed runner
examples/        a hand-written suite to exercise the runner
docs/            PRD, security model, roadmap, ADRs
tests/           unit and Docker integration tests
```

## Engineering

- Python 3.12, asyncio, Pydantic v2, `mypy --strict`, ruff, pytest with an
  85% coverage gate.
- CI on every push and pull request: lint and types, unit tests, ShopLite tests,
  seeded-bug check, Docker integration tests, `pip-audit`, `gitleaks`.
- Decisions are written down: [docs/decisions](docs/decisions).

## Documents

- [Product requirements](docs/PRD.md)
- [Security model](docs/security.md)
- [Roadmap](docs/roadmap.md)
- [Architecture decisions](docs/decisions)
- [Changelog](CHANGELOG.md)

## Known limitations

- Agents are not implemented yet (week 2).
- The in-process network guard can be undone by test code; the internal Docker
  network is the real boundary ([ADR-002](docs/decisions/ADR-002-sandbox.md)).
- ShopLite keeps its state in memory and is meant only as a benchmark target.

## License

[MIT](LICENSE)
