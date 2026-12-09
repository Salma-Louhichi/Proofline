# Roadmap

Nine weeks, 1 December 2026 → 31 January 2027. Each week has a "done when"
check; if a week slips, scope is cut in the order listed in the PRD, never from
weeks 1–2.

## Week 1 (1–7 Dec): foundations and the target app

- [x] Repo, `pyproject.toml`, ruff, mypy `--strict`, pytest, pre-commit, `ci.yml`
- [x] `docs/PRD.md`
- [x] ShopLite: FastAPI API and web UI, 12 user stories, OpenAPI spec, its own tests
- [x] First 8 seeded bugs as patches, `bugs.yaml`, `proofline bench check`, branch generator
- [x] Runner container: runs a pytest folder against a target URL, collects JUnit XML and artifacts

Done when: `docker compose up` starts ShopLite and a runner can test it. ✅

## Week 2 (8–14 Dec): MVP, API tests from user stories

- [x] LLM client (Azure OpenAI or any OpenAI-compatible endpoint) with token counting and a price table
- [x] Test Planner and Test Author for API tests, tool-calling loop with Pydantic outputs
- [x] Run generated tests in the runner; Markdown report with passed, failed and cost
- [x] Guardrails v1: budget cap, write scope wired into the Test Author
- [x] Tag v0.1.0
- [ ] README GIF (moved to week 9 with the demo video)

Done when: one command finds at least 3 of the 8 seeded API bugs. ✅ 8 of 8 with gpt-5-mini, $0.09 per run.

## Week 3 (15–21 Dec): orchestrator, state and MCP

- [x] State machine persisted in PostgreSQL (Alembic), resume after crash, cancel
- [x] FastAPI REST API: create run, get run, list results, cancel
- [x] `runner-mcp` and `specs-mcp`; agents call tools only through MCP
- [x] Fake LLM client replaying scripted tool calls for unit tests (done in week 2)

Done when: a run survives `docker compose restart` and finishes. ✅ Released by the old worker, resumed 2 s later, completed ($0.083).

## Week 4 (22–28 Dec): UI testing with the browser

- [x] Playwright MCP container; Explorer agent builds a site map of ShopLite
- [x] Test Author writes Playwright UI tests with page objects
- [x] Seed the remaining 12 bugs (UI, auth, data, regressions)
- [x] Parallel execution with an asyncio semaphore (opt-in per target, ADR-008)

Done when: UI tests find at least one seeded UI bug. ✅ B09 and B10 (and B08 through the UI); 16 of 20 overall.

## Week 5 (29 Dec–4 Jan): triage, repair and bug reports

- [x] Rerun logic and flaky detection in plain Python
- [x] Triage Analyst, repair loop (3 attempts), Bug Reporter with screenshots and traces
- [x] NEEDS_HUMAN queue and HTMX review pages
- [x] `tracker-mcp`: GitHub Issues and test PRs, blocked without an approval token

Done when: a seeded bug becomes an approved issue with steps to reproduce. ✅ Mechanism done and tested end to end; the live demo run's reports wait for a human reviewer.

## Week 6 (5–11 Jan): RAG, tracing and the benchmark

- [x] RAG over stories, criteria and OpenAPI (BM25 + vectors, RRF; JSON file, pgvector or Azure AI Search); traceability matrix in every report
- [x] OpenTelemetry spans with tokens and dollars as attributes; Jaeger locally, Application Insights on Azure
- [x] `proofline bench` and the trap app; first full results committed

Done when: the full benchmark runs unattended and is scored automatically. ✅ 14 of 20 seeded bugs, 3 false reports, $0.24 per run.

## Week 7 (12–18 Jan): Azure with Terraform

- [x] Terraform modules and the dev environment on Azure
- [x] Azure AI Search, Key Vault, Application Insights
- [x] `deploy.yml` with OIDC, plan comment, manual approval, smoke test; budget alert

Done when: a run started through the Azure API completes on Azure. See
[azure.md](azure.md) for what the student subscription allowed and refused.

## Week 8 (19–25 Jan): Bicep, CI integration and ablations

- [x] Bicep version of the runner job; ADR comparing Terraform and Bicep (ADR-013)
- [x] Reusable `proofline-action` on ShopLite pull requests
- [x] The ablations (no RAG, no Explorer, no repair, gpt-4.1-mini) and the Schemathesis baseline
- [ ] ~~Second app (a RealWorld implementation)~~ cut, as the PRD's scope order
  allows: a second app needs its own stories, seeded bugs and answer key to be
  scored, and the time went into making the ablations and the Azure path real.
  Results are therefore from one app (stated in the README's limitations).

## Week 9 (26–31 Jan): documents, polish and demo

- [x] `architecture.md`, `cost-assessment.md`, `runbook.md`, 13 ADRs
- [x] README with headline numbers, 3-command quickstart, known limitations
- [x] Demo script ([demo-script.md](demo-script.md)); tag v1.0.0; scale Azure down
- [ ] Record the 3-minute video and the README GIF (needs a person at the screen)

## After v1.0: a product for many companies

Four phases. The QA quality items (marked **QA**) sit in the phase whose work
they depend on.

### Phase 1: multiple customers ✅

- [x] Organizations, members, projects; an organization id on every run table
- [x] PostgreSQL row-level security, with tests that try to read another organization's data
- [x] Sign-in through an identity provider (Auth0), also with no internet egress (ADR-015)
- [x] Projects in the UI, with domain verification before any run
- [x] One sandbox network per run, labelled with the customer (Docker; on Azure the sealed subnet)

### Phase 2: fit into how teams already work

- [x] **QA 1** Code decides broken tests: a request to an endpoint, or with a body, the OpenAPI document does not have
- [x] **QA 2** Self-check: the last failing request is replayed outside the test; a failure that does not reproduce goes to a human, not to a report
- [x] **QA 3** Evidence on every report: the real request and response, the replay and the reruns, written by code
- [x] **QA 8** Test access per project: a test account or token given once, used by every test
- [x] Setup wizard: from spec to first run in about 10 minutes (sample project, story import, a setup checklist per project, guided tour)
- [x] **QA 9** CI status: the GitHub Action starts a run on a pull request or deploy, reports a check and comments
- [x] Stories imported from Jira, Linear and GitHub Issues (their exports; criteria found by code, reviewed before saving)
- [x] Approved bugs filed in Jira, Linear or GitHub, per project
- [x] Slack or Teams messages: a run finished, reports waiting for review

### Phase 3: worth paying for every month

- [x] Scheduled runs (nightly) and a history per project
- [x] **QA 4** Regression across runs: newly failing, fixed, still failing
- [x] **QA 5** Duplicate detection across runs: link to the earlier report instead of a new one
- [x] **QA 6** Coverage view: acceptance criteria × tests, with failed authoring visible
- [x] Tests that adapt between runs (the repair loop applied to the stored suite)
- [x] **QA 7** Flaky-test quarantine: flakiness tracked per test over time
- [x] A dashboard per project: cost, time saved, bugs prevented

### Phase 4: getting paid and earning trust

- [x] **QA 10** Cost and usage per organization: monthly budget cap and run quota
- [x] Stripe plans and usage billing (usage included per plan; [billing.md](billing.md))
- [ ] **QA 11** Audit log export (CSV, JSON): who approved what, and when
- [ ] Retention settings, a data processing agreement, EU hosting as a selling point
- [ ] Pricing page, security page, demo request form, public documentation
