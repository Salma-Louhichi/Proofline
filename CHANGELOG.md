# Changelog

All notable changes are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Languages

- The public pages (home, pricing, security, documentation, demo request,
  sign-in) are in English, French, German and Arabic, right to left for Arabic.
  A first visit uses the country of the visitor's address, then the browser's
  languages; a note says so once, and the footer changes it. The country comes
  from a table shipped with Proofline: no service is asked, no address is stored.

### Audit of 2026-12-10

Found by running the product for real and comparing its claims with its code.

- **Signals**: a run whose only failures are already reported bugs no longer
  passes the GitHub check or says "no product bug found"; a bug that was fixed
  and came back is reported again; quarantine expires; a report a reviewer
  rejected is not drafted again every night.
- **Azure**: the worker could not open test access, tracker tokens or chat
  webhooks (no session secret), and browser stories were always marked failed.
- **Test access** survives an application that forgets sessions (a reset, an
  expiry): a 401 signs in again and repeats the request once. The sandbox waits
  up to a minute for an application that sleeps when idle.
- **Sandbox on Azure**: a temporary error (a 500 from Azure, an API restart) is
  tried again for about half a minute; a single one used to fail the whole run.
- **Test Author** is told at once about a name its test never defines (usually a
  helper using a fixture it was not given); collecting tests cannot see it.
- **Browser tests**: the analyst, the repair and the bug report show what the page
  said when the test failed (fields that look like secrets are masked).
- **Triage** handles test files side by side, three at a time; executions still
  take turns on the one application.
- **Coverage** counts a repaired test with the result of its repair, and says so.
- **Approvals**: an organization's API key can no longer approve, reject or
  decide; a signed-in reviewer does. Runs can be cancelled from their page.
- **Triage**: the analyst sees the recorded requests; guessed pages, documented
  success statuses and values over documented limits are the test's mistake, by
  code; broken tests found by code are repaired; the Test Author always sees
  the operations the test data names.
- **Costs**: a monthly ceiling for all customers together
  (`PROOFLINE_PLATFORM_MONTHLY_USD`), three Free organizations per person, and
  model calls that give up after two minutes.
- Demo requests are readable in the operator's organization.

### Added

- A public site: pricing (from the plans in code), security (the controls,
  the data region, how to report a vulnerability), documentation (from
  first project to the GitHub Action and the REST API) and a demo request
  form (stored, rate limited, a hidden field against bots, emailed to the
  operator when mail is configured; `proofline demo list`).
- Settings → Data: where the data is stored (the EU region), a retention
  period after which finished runs are deleted, and deleting the
  organization (the owner, typing its name). A public data processing
  agreement (/legal/dpa) with the sub-processors.
- An audit log per organization (Settings → Audit log): sign-ins, members,
  keys, projects, runs and every decision, with who and when; filtered by
  action and dates; exported as CSV or JSON. Append-only in the database.
- Billing with Stripe ([billing.md](docs/billing.md)): Payment Links per paid
  plan carrying the organization, a signed webhook that moves the plan with
  the subscription (Free when cancelled or unpaid), and the customer portal.
  Proofline never calls Stripe, so it works without internet egress.
- Plans and monthly usage limits per organization (Settings → Usage): runs
  and a model budget per calendar month, a number of projects (the sample
  does not count), and an owner's lower budget cap. Over a limit, a run is
  refused with the reason and the reset date; each run's cap is what is left
  of the month's budget.
- A dashboard per project (last 30 days): criteria passing and the change,
  bugs caught and the share of decided reports approved, estimated time saved
  (with its assumptions shown), cost; charts of criteria per run, tests
  passing and cost per run, each mark with a tooltip, failing hatched, and the
  same numbers as a table.
- Tests that adapt between runs: stories unchanged since the project's
  previous run (same text, criteria, test data and API document) keep that
  run's cases and tests; only new or changed stories are planned and written.
  Carried-over tests that break are repaired as usual, and the repaired files
  are what the next run inherits. *Write every test again* starts over.
- Scheduled runs: every day or every weekday at an hour (UTC), per project.
  The worker claims each slot with a conditional update, so several workers
  start one run per slot, and downtime starts one catch-up run, not a backlog.
- Known bugs: a product failure on the same criterion with the same signature
  as an earlier run's report is linked to it, not reported again; the run page
  lists them under "Already reported, still failing".
- Flaky quarantine: a test judged flaky in 2 of the project's last 5 runs has
  its failures counted as flaky at once, with no reruns and no model.
- Runs compared per acceptance criterion with the previous run of the same
  project: newly failing, fixed, still failing, criteria gained or lost.
- A coverage view on every run: each criterion passing, failing (a product
  bug), unclear (a broken, flaky or blocked test) or untested, with its tests,
  why a test was not written, and its bug reports.
- A setup checklist on each new project's page, until its first run: the
  domain, test access, where bugs go, the first run, each linked to its
  section, with the next step highlighted.
- Slack or Microsoft Teams messages (Settings → Notifications): when bug
  reports wait for review, a plan waits for approval, or a run fails or
  finishes, with a button to the run. One sealed webhook per organization,
  only the services' own hosts, with a test message on saving.
- Approved bugs filed in each project's own tracker: GitHub Issues (and the
  test pull request), Jira (a Bug, Atlassian document format) or Linear (an
  issue in the team). Tokens are sealed per project. When the tracker cannot
  be reached, the report stays approved and says why, and the run finishes.
- Stories imported from Jira (CSV), Linear (CSV) and GitHub Issues (JSON)
  exports on the New project page. Acceptance criteria are found by code
  (an "Acceptance criteria" heading, checklists, Given/When/Then), issues
  without any are listed as skipped, and the result is shown for review.
- The GitHub Action reports back: it starts a run for a project with an API
  key, fails the check while bug reports wait for a decision (`fail-on`),
  keeps one comment per pull request up to date, and writes a job summary.
  Proofline is only called inbound, so it works without internet egress.
- Test access per project: a test account (signed in once per batch through
  the login endpoint) or a fixed header, stored encrypted and bound to the
  organization. Tests use the new `auth_api` fixture instead of guessing how
  to sign in; the Test Author is told when it is available.
- Evidence on every failure: the sandbox records each request the `api`
  client sends and attaches a failed test's last exchanges to the JUnit
  report, with secrets masked. The last read-only request is replayed once
  outside the test. Bug reports end with an *Evidence* section written by code.
- Code-first triage against the contract: a failure on an endpoint, method or
  request body the OpenAPI document does not have is a test bug, decided
  without a model and never reported. A product bug whose replay answers
  differently goes to a human instead of a report.
- The roadmap's B2B phases, with the QA quality items placed in them.

- Organizations ([ADR-014](docs/decisions/ADR-014-multi-tenancy.md)): every
  run, event, test file, failure, bug report and approval belongs to one;
  existing data moves to a default organization (migration 0005). Each request
  and each run acts for one organization, enforced by the repository and by
  PostgreSQL row-level security.
- Sign-in with OpenID Connect (Entra ID, Auth0, Okta): PKCE, state, nonce and
  signature checks, server-side sessions, onboarding, an organization
  switcher. Roles: owner, admin, reviewer, viewer. Members are invited by email
  and join when the provider confirms the address.
- Approvals record the signed-in user's id, and the organization is inside the
  signed token.
- API keys per organization (`pl_…`) under *Settings → API keys*: stored as
  hashes, shown once, revocable.
- Projects under *Settings → Projects*: base URL, test environment or not,
  stories and OpenAPI (uploaded or pasted, validated). A domain check (DNS TXT
  `_proofline.<host>` or `/.well-known/proofline-verification.txt`) is needed
  before any run; private addresses are refused. A run freezes the project.
  `POST /api/runs` takes `{"project": "<slug>"}`.
- One internal Docker network per run, labelled with its organization: only
  the run's containers and one route to its target, through a forwarder
  for applications on the internet. It is removed when the run stops.
- Terraform: `PROOFLINE_PUBLIC_URL`, a generated session secret, and optional
  OpenID Connect settings (docs/azure.md, "Sign-in").

- A public landing page at `/`: what Proofline does, the six steps, the
  benchmark and ablation results, the guardrails, with links to the source and
  the documents.
- One design system for the site and the review pages (`ink.css`): IBM Plex
  Sans and Mono served from the app, light and dark themes, keyboard focus,
  reduced motion, print styles, a favicon.
- Review pages: run summary (tests passed, failures, reports, cost), decision
  progress, screenshot grid, a SHA-256 fingerprint of what each approval is
  signed over, line numbers on test files, a live view of running runs.
- Sign out; sign-in returns to the page you asked for (only pages under
  `/review`) and remembers your name.
- HTML error pages (404, 403, 500) outside `/api`, and security headers on every
  page (Content-Security-Policy without inline script or style,
  `X-Frame-Options`, `nosniff`, `Referrer-Policy`), not on `/docs`.
- `robots.txt`: the landing page is indexed, `/review` and `/api` are not.
- Terraform output `domain_verification_id` and the steps to put the API on a
  custom domain (docs/azure.md).

- Sign-in without internet egress ([ADR-015](docs/decisions/ADR-015-sealed-sign-in.md)):
  the deploy pins the identity provider's metadata and keys, and the provider
  posts the ID token back through the browser, so sign-in works on Azure while
  the subnet stays closed.

- A guide at `/guide` (linked from the menu and the new-project page) explains
  the words, the first run, a real user-stories example, domain proof, the run
  stages, roles and CI. *Try the sample app* adds ShopLite, which the
  deployment runs, as a verified project, so a new organization can start a
  run at once.

- Onboarding: a getting-started checklist on Reviews that ticks itself from the
  organization's data; a spotlight tour on Reviews, New project and project
  pages, shown on the first visit and replayable from *Help*; the guide
  rebuilt with progress, step cards, a playable run timeline, a glossary and
  copy buttons.
- A logo (`docs/brand/`): a green check landing on a line, also the favicon.

### Fixed

- Roles: invitations offer reviewer or viewer only; the owner cannot be changed
  or removed from the app, and nobody changes their own role. The operator
  changes owners with `proofline orgs set-role`.
- The sample project on Azure pointed at `http://shoplite:8000` (the docker
  compose address), so every test timed out: the API now reads the Azure
  targets file like the worker, and sample projects follow the deployment's
  sample address.
- A run where no test reached the application stops at once with a plain
  reason instead of rerunning, analysing and repairing every timeout for an
  hour; `ConnectTimeout` counts as an environment problem.
- Runs started from the app on Azure failed at the Explore step
  (`MCPError: Connection closed`): its browser needs Docker, which Azure
  workers lack. Exploration is now off where the sandbox is not Docker
  (ADR-012), and a browser that cannot start skips exploration instead of
  failing the run.

### Changed

- Invitations are emailed when a mail server is configured (`PROOFLINE_SMTP_*`);
  otherwise the members page shows the email ready to send (*Open in my email*).
- Runs can be downloaded: the report, each bug report, or everything as a zip
  (report, bug reports, generated tests, results, plan). Bug reports filed by
  the built-in tracker no longer show a `file://` link.
- The run timeline is horizontal; exploration that did not happen shows as
  skipped. The guide's team and CI section is clearer, with the new roles.
- The run page no longer redraws every 5 seconds: it polls a small status
  endpoint, shows a countdown ring, and redraws only when something changed.
  A *Happening now* card explains the current stage in plain words, and a
  timeline shows each stage reached and how long it took. *Notify me when it
  ends* plays a chime and shows a desktop notification when the run finishes
  or needs a decision.
- Every deploy keeps the worker count from the `WORKER_REPLICAS` variable; before,
  each automatic deploy stopped the worker and queued runs waited.
- Deploys to `dev` no longer wait for an approval; only `main` may deploy.
- The deploy starts the PostgreSQL server first if it was stopped between demos;
  a stopped server made `terraform plan` fail.
- The review pages use the new sign-in; the API-token sign-in remains for local
  use (`PROOFLINE_TOKEN_SIGN_IN`) and acts for the default organization.
- `POST /api/runs` with `target` (registered in `targets.yaml`) is limited to
  the default organization; an invalid key is now 401 instead of 503.
- The API container app is named `proofline`, so its address is
  `https://proofline.<environment domain>` instead of `ca-proofline-dev-api.…`.
  The next deploy recreates the app (new address, same database).
- Static files are served from `/static` instead of `/review/static`.

## [1.0.0] - 2026-12-04

The nine-week plan, complete.

### Added

- First full run on Azure, recorded in `docs/results.md`: 41 tests through 85
  Container Apps Job executions, no false bug report, $0.29.
- `docs/demo-script.md` (the 3-minute demo), an Azure deployment section in
  `docs/architecture.md`, ablation costs in `docs/cost-assessment.md`.

### Changed

- The worker's identity starts runner jobs as *Container Apps Jobs Operator*
  on the job only (was Contributor).
- The runner job works in private temporary directories; paths sent to it are
  relative to the suite.
- Third-party GitHub Actions are pinned by commit; write permissions are
  granted per job.

### Not done

- The demo video and README GIF need a person at the screen; the script is
  ready.
- A second benchmark application was cut (PRD cut order).

## [0.5.0] - 2026-12-03

RAG, tracing, the full benchmark, and Azure.

### Added

- INDEXING state and hybrid retrieval (BM25 + embeddings, reciprocal rank
  fusion) over stories, criteria and OpenAPI operations; stores: JSON file,
  pgvector, Azure AI Search. `spec_context` = `rag`, `full` or `none`.
- Traceability matrix (criterion → cases → tests → result) in every report.
- OpenTelemetry spans for runs, steps, agents, LLM calls and MCP tools, with
  tokens and dollars as attributes; Jaeger locally, Application Insights on Azure.
- `proofline bench run`: one suite generated on clean ShopLite, replayed on all
  20 seeded bugs, scored automatically; `--no-explore`, `--max-repairs 0`,
  `--spec-context none` and `--model` for ablations.
- `proofline bench baseline` (Schemathesis) and `proofline bench trap` (prompt
  injection and a flaky endpoint).
- Azure: Terraform modules (network, data, AI, security, Container Apps,
  monitoring), a Bicep version of the runner job, `infra.yml` (checkov),
  `deploy.yml` (OIDC, manual approval, smoke test), `bench.yml`.
- Container Apps Job sandbox backend (`PROOFLINE_SANDBOX_BACKEND=aca`) with a
  scoped token per job.
- `proofline-action`: run Proofline on a pull request.
- Docs: architecture, cost assessment, runbook, Azure, ADR-011 to ADR-013.

### Fixed

- Container Apps could not pull images or reach PostgreSQL, Azure OpenAI and AI
  Search through the egress allowlist; each needs a different service tag
  (see `docs/azure.md`).
- Overriding the model per run kept the default model's sampling parameters
  (a reasoning effort sent to gpt-4.1-mini was refused).
- An Azure AI Search index was exported before its documents were searchable.
- Starting the runner job on Azure: the NSG now allows Azure Resource Manager,
  and the ARM token comes from the synchronous credential (the async one needs
  aiohttp).
- Reruns and repairs of tests inside classes, and of tests whose parametrize
  ids are free text (`[alice@example.com]`); an unselectable test is triaged
  without reruns instead of failing the run.
- runner-mcp reports the cause of remote sandbox failures instead of a generic
  tool error.

## [0.4.0] - 2026-11-30

Triage, repair, bug reports and human approval.

### Added

- TRIAGING state: every failure is rerun 3 times (flaky decided by code), rules
  for sandbox-policy and environment failures, a Triage Analyst (`triage.v1`)
  for the rest with confidence, a human queue below 0.7, and a repair loop
  (`author-repair.v1`, at most 3 attempts per test).
- Bug Reporter (`reporter.v1`, then `reporter.v2` with duplicate merging):
  steps, expected, actual, evidence and screenshots in a fixed format.
- Gates: optional plan review (PLAN_REVIEW) and approval of bug reports,
  uncertain verdicts and the test PR (AWAITING_APPROVAL → PUBLISHING →
  PUBLISHED / CLOSED). Parked runs are never claimed by workers.
- Ed25519-signed approval tokens bound to the exact content; `tracker-mcp`
  (local and GitHub backends) refuses to publish without a valid token.
- Review pages (Jinja2 + vendored HTMX 2.0.4), review endpoints in the REST
  API, and `proofline review`, `proofline resume`, `proofline keys generate`.
- `proofline bench serve`: ShopLite with chosen seeded bugs as the
  `shoplite-demo` target.
- Safe test selection for reruns (validated pytest node ids).
- Migration 0003 (failures, bug_reports, approvals); ADR-009, ADR-010.

### Fixed

- Jinja2 and python-multipart are now dependencies of Proofline itself (the
  API container could not start the review pages).

## [0.3.0] - 2026-11-30

UI testing and the full 20-bug benchmark: 16 of 20 seeded bugs found for $0.11.

### Added

- Explorer agent (`explorer.v1`) using Microsoft's Playwright MCP in a
  throwaway, locked-down container on the internal network; it records a site
  map of roles and accessible names (new EXPLORING state, `runs.sitemap`,
  migration 0002).
- UI Test Author (`author-ui.v1`): pytest-playwright tests with page objects and
  role/label selectors only.
- Runner image with Chromium; failure screenshots and traces kept as
  artifacts; browser tests skipped on read-only targets.
- `planner.v2` and a code check on the plan: every criterion gets a case, and
  every criterion that mentions the UI gets a UI case, else the Planner is
  asked once more.
- Parallel test batches per story folder, limited per target
  (`parallel_batches`, default 1).
- 12 more seeded bugs (B09–B20): UI, auth, data and error-handling
  regressions; 20 in total, each proven detectable.
- Docs: results by bug type, ADR-007 (browser exploration), ADR-008 (parallel
  batches), architecture and security updates.

### Changed

- Agent errors now include the last validation error and the start of the reply.
- Sandbox: 512 processes and 256 MB shared memory (Chromium).

## [0.2.0] - 2026-11-30

Runs are now durable: a persisted state machine, a worker with leases, a REST
API and MCP tool servers. A run restarted mid-authoring resumed on a new
worker and completed.

### Added

- Persisted run state machine (queued → planning → authoring → executing →
  reporting → completed, or failed / cancelled / stopped) with an audit trail;
  SQLAlchemy 2 async models and Alembic migrations, on PostgreSQL or SQLite.
- Engine with resumable, idempotent steps; spend persisted per LLM call and
  budgets carried across resumes.
- Worker with leases and heartbeats, graceful handover on SIGTERM, recovery
  after a crash, cancel with container clean-up.
- REST API (FastAPI) with bearer-token auth: create, list, inspect, results,
  report, cancel.
- MCP servers: `runner-mcp` (author mode: `write_test`, `check_tests`; executor
  mode: `run_tests`) and `specs-mcp` (`search_specs` with BM25, `get_story`,
  `get_openapi`). Agents use tools only through MCP; tool processes never
  receive LLM credentials.
- Prompt `author.v2` (adds the specs tools).
- Docker image for the API and worker; compose now runs PostgreSQL, the API
  (port 8090) and a worker.
- Docs: architecture (components, state diagram, crash safety), ADR-005,
  ADR-006, security model updates.

### Removed

- The in-memory MVP pipeline (`pipeline.py`), replaced by the engine.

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

[Unreleased]: https://github.com/Salma-Louhichi/proofline/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v1.0.0
[0.5.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.5.0
[0.4.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.4.0
[0.3.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.3.0
[0.2.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.2.0
[0.1.0]: https://github.com/Salma-Louhichi/proofline/releases/tag/v0.1.0
