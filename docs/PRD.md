# Proofline: product requirements

Status: draft v1 · Owner: Salma Louhichi · Last updated: 2026-11-30

## Problem

Teams increasingly ship code written or modified by AI agents. Code review alone
does not tell you whether a change still meets its requirements: you need tests
that exercise the running application, and someone has to read the failures and
decide which ones are real bugs. Writing and maintaining those tests is slow, and
generic LLM "test generators" add a new problem: flaky or wrong tests that report
bugs that are not there.

## Goal

Proofline is a team of QA agents. Given a web application, its user stories and
its OpenAPI spec, it plans tests, writes and runs API and UI tests, triages the
failures and drafts bug reports, and then waits for a human to approve before
anything is filed or merged.

The defining property: **every reported bug comes with proof**. A bug report is
only drafted after a deterministic rerun has confirmed the failure, and it links
the requirement it violates, the test that shows it, and the evidence (response,
screenshot, trace).

## Users

| User | Needs |
| --- | --- |
| QA engineer | A first test suite for a new feature in minutes, with traceability to acceptance criteria. Triage that separates product bugs from test bugs and flakiness. |
| Developer on a pull request | A short, trustworthy comment: what was tested, what broke, with a link to approve the bug reports. |
| Engineering lead | Evidence that the agent is worth running: detection rate, false-report rate and cost per run. |

## Scope (v1.0, end of January 2027)

1. **Inputs**: user stories with acceptance criteria (YAML or Markdown), an
   OpenAPI 3 spec, and the base URL of a registered test environment.
2. **Planning**: a risk-ranked test plan with one or more test cases per
   acceptance criterion. Optional human edit and approval (gate 1).
3. **Exploration**: a browser agent maps pages, forms and accessible names.
4. **Authoring**: pytest API tests (httpx) and Playwright UI tests (page
   objects, role and label selectors only).
5. **Execution**: tests run only in a sandboxed, throwaway container that can
   reach the app under test and nothing else.
6. **Triage**: failing tests are rerun up to 3 times in plain Python before any
   LLM looks at them; verdicts are product bug, test bug, flaky or environment.
   Test bugs go back for repair (max 3 attempts); low-confidence verdicts go to
   a human queue.
7. **Reporting**: reproducible bug reports and a requirement-coverage matrix.
   Nothing is filed and no test PR is opened without human approval (gate 2).
8. **Interfaces**: CLI, REST API, HTMX review pages, a reusable GitHub Action.
9. **Operations**: persisted run state (resume after crash, cancel), budgets in
   dollars, time and tool calls, OpenTelemetry traces with cost per run, Docker
   locally and Azure via Terraform.

## Non-goals

- Load, performance or penetration testing.
- Testing production systems. Unregistered targets are refused, and targets not
  marked as test environments are read-only.
- Replacing human judgement on what is a bug: Proofline drafts, humans decide.
- Native mobile or desktop apps.
- A general-purpose agent framework; the orchestrator is purpose-built.

## Success metrics

Measured by `proofline bench` on apps with seeded bugs (see `benchmark/`), and
reported per bug type, not just as a total:

| Metric | Definition | v1.0 target |
| --- | --- | --- |
| Bug detection rate | Seeded bugs reported ÷ seeded bugs | ≥ 75% |
| False bug reports | Reports on the clean branch | 0 |
| Triage accuracy | Correct verdicts ÷ failures | ≥ 85% |
| Test validity | Generated tests passing on the clean branch ÷ generated | ≥ 90% |
| Requirement coverage | Criteria with ≥ 1 passing test ÷ criteria | ≥ 90% |
| Cost | Dollars per full run on ShopLite | ≤ $1.50 (hard cap) |
| Time | Minutes per full run on ShopLite | ≤ 20 |

Every result is compared with a non-LLM baseline (Schemathesis, property-based
testing from the OpenAPI spec), so the value of the agents is measured, not
assumed.

## Constraints

- One developer, 9 weeks, about 20 hours a week.
- Cloud spend within a $100 student credit; everything must also run locally
  with `docker compose`.
- Security guardrails are part of every milestone, not a final phase.

## Milestones

| Version | Date | Content |
| --- | --- | --- |
| v0.0.x | 7 Dec 2026 | Foundations: ShopLite, 8 seeded bugs, sandboxed runner, CI |
| v0.1.0 (MVP) | 14 Dec 2026 | API tests from user stories, run and reported, with cost |
| v0.2–0.5 | Dec–Jan | State machine and MCP tools, UI tests, triage and approvals, RAG and tracing |
| v0.6–0.8 | Jan 2027 | Azure with Terraform, Bicep comparison, GitHub Action, ablations |
| v1.0.0 | 31 Jan 2027 | Documentation, results table, demo |

See [roadmap.md](roadmap.md) for the weekly plan.

## Risks

| Risk | Mitigation |
| --- | --- |
| Scope too large for one person | Cut order: second benchmark app → GitHub Action → Bicep module → UI tests. Guardrails, tracing, evaluation and the human gate are never cut. |
| Brittle UI tests | Accessible-name selectors only; repair loop capped at 3. |
| Flakiness reported as bugs | Reruns decide flakiness deterministically before LLM triage. |
| LLM cost during development | Local models and recorded sessions for tests; per-run dollar cap. |
| Seeded bugs too easy | Include subtle bugs (rounding, permissions, time zones); report per bug type. |
