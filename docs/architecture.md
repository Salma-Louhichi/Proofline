# Architecture

Status: v1.0.0 (API and UI tests, RAG, triage, repair, bug reports, human approval, tracing, benchmark, Azure).

## Components

```mermaid
flowchart LR
    U[User / CI] -->|REST + bearer token| API[API<br/>FastAPI]
    CLI[CLI] --> DB
    API --> DB[(PostgreSQL<br/>runs, events,<br/>story work, test files)]
    W[Worker] <-->|lease + heartbeat| DB
    W --> E[Engine<br/>state machine]
    E --> P[Test Planner]
    E --> X[Explorer]
    E --> A[Test Authors<br/>API and UI]
    P & X & A --> LLM[(Azure OpenAI)]
    X -->|stdio MCP via docker run| PW[[Playwright MCP<br/>container]]
    PW -->|internal network only| T
    A -->|stdio MCP| RM[runner-mcp<br/>author mode]
    A -->|stdio MCP| SM[specs-mcp]
    E -->|stdio MCP| RX[runner-mcp<br/>executor mode]
    RM & RX -->|docker run| S[[Sandbox container]]
    E --> TA[Triage Analyst<br/>Bug Reporter]
    TA --> LLM
    H[Human reviewer] -->|review pages / CLI<br/>signs approvals| API
    E -->|stdio MCP + signed token| TR[tracker-mcp]
    TR --> GH[(GitHub issues / PR)]
    S -->|internal network only| T[App under test]
```

- **API** (`proofline api`) only reads and writes the database. It never holds
  LLM credentials and never starts containers.
- **Worker** (`proofline worker`) claims runs and drives them with the
  **engine**. It is the only component with LLM credentials and Docker access.
- **Agents** reach tools only through **MCP**. Each MCP server is a subprocess
  started for one purpose, with its scope fixed by environment variables
  (target, workspace, mode). A model can call `write_test`, but cannot choose
  where it writes or which app it tests.
- **runner-mcp** is the only path to code execution: every test batch runs in a
  fresh, locked-down container on the internal sandbox network.

## Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: POST /api/runs
    queued --> indexing
    indexing --> planning: requirements embedded (cached per corpus)
    planning --> plan_review: gate 1 (optional)
    plan_review --> exploring: human approves
    planning --> exploring
    exploring --> authoring: site map saved (skipped without UI cases)
    authoring --> executing
    executing --> triaging: results saved
    triaging --> reporting: reruns, verdicts, repairs, bug reports
    reporting --> awaiting_approval: something to approve
    reporting --> completed: nothing to approve
    awaiting_approval --> publishing: every item decided (gate 2)
    publishing --> published: approved items filed
    publishing --> closed: everything rejected
    completed --> [*]
    published --> [*]
    closed --> [*]
```

`plan_review` and `awaiting_approval` are *parked*: no worker holds them, the
review service moves them on. Any active or parked state can also end in
`failed`, `cancelled` or `stopped` (budget).

Every transition is checked against this graph (`orchestrator/states.py`) and
written to `run_events` with the time, the states and the reason.

## Crash safety

| What | How |
| --- | --- |
| Ownership | A worker owns a run while its lease is fresh. Claiming is one conditional `UPDATE` (compare-and-set), so two workers never own the same run. The lease is renewed every 10 s (lease/3). |
| Graceful restart | On SIGTERM the worker cancels the driving task, removes the run's sandbox containers and releases the lease at once: another worker resumes within seconds. |
| Hard crash | Nobody renews the lease; after 30 s any worker claims the run again and resumes it (`resumed` event, `attempts` + 1). |
| No repeated work | Each step skips what is stored: a saved plan is not re-planned, finished stories are not re-authored, test files are rebuilt from the database before execution. |
| No lost money | Every LLM call's cost is written to the run immediately; a resumed run starts its budget from the stored spend and the original start time. |
| Cancel | `POST /api/runs/{id}/cancel` sets a flag; the worker's heartbeat sees it, stops the run, removes its containers and records `cancelled`. |

Verified end to end: a run restarted with `docker compose restart worker` in the
middle of authoring was released, resumed 2 seconds later by the new worker,
skipped the 4 stories already written and completed (12 stories, 33 tests,
$0.083).

## Data model

| Table | Holds |
| --- | --- |
| `runs` | state, frozen config (model, caps, input files), plan, site map, execution result, report, cost by agent, lease, cancel flag |
| `run_events` | append-only audit trail |
| `story_work` | authoring status per story and kind (`US-08`, `US-09:ui`): `done` or `failed` |
| `test_files` | generated modules (path, content); the source of truth for execution and repairs |
| `failures` | every failing test: reruns, verdict, confidence, who decided, repair attempts |
| `bug_reports` | drafted reports (title, severity, criterion, Markdown body, attachments), status, issue URL |
| `approvals` | each human decision, approver (and their user id), reason, content hash and signed token |
| `organizations` | customers; every row above carries its `org_id` |
| `users`, `memberships`, `invitations` | people (issuer and subject from the identity provider), their role per organization, pending invitations by email |
| `web_sessions` | signed-in browsers (SHA-256 of the cookie, user, current organization, expiry) |
| `api_keys` | per-organization keys for CI (SHA-256, prefix, last use, revocation) |
| `projects` | an organization's applications: base URL, test environment or not, stories, OpenAPI, domain verification |

Every tenant table has a row-level security policy in PostgreSQL: rows are
visible and writable only when `org_id` matches the organization the
transaction acts for ([ADR-014](decisions/ADR-014-multi-tenancy.md)). A run of
a project freezes the project (target and input files) into its config.

Migrations: Alembic (`proofline db upgrade`). A unit test fails if the models
and the migrations ever differ.

## Interfaces

| Interface | Commands / routes |
| --- | --- |
| CLI | `proofline run`, `worker`, `api`, `runs list`, `runs cancel`, `db upgrade`, `bench check/score/branches`, `sandbox run`, `targets list` |
| Review | `/review` pages (HTMX), `proofline review show/plan/bug/test-pr/verdict`, `GET /api/runs/{id}/review` and the `.../decision` routes |
| Web | `/` landing, `/review/login` and `/auth/start` → `/auth/callback` (OpenID Connect), `/onboarding`, `/review` runs and decisions, `/settings/projects` (create, verify the domain, start runs), `/settings/members`, `/settings/api-keys` |
| REST | `POST /api/runs` (`project` or, for the default organization, `target`), `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/results`, `GET /api/runs/{id}/report`, `POST /api/runs/{id}/cancel`, `GET /api/health` |
| MCP | runner-mcp: `write_test`, `check_tests` (author) / `run_tests` (executor, parallel batches per target); specs-mcp: `search_specs`, `get_story`, `get_openapi`; Playwright MCP (Explorer): navigation, snapshots, clicks, typing, forms; tracker-mcp: `draft_issue`, `open_test_pr` (signed approval required) |


## Retrieval (RAG)

Stories and API operations are chunked and embedded during `indexing`
(cached by a hash of the corpus and the model). Search is hybrid: BM25 for
exact identifiers, vectors for paraphrases, fused with reciprocal rank fusion.
The Test Author gets the operations retrieved for its story; `specs-mcp`
serves `search_specs` from a JSON export of the index. Stores: JSON file
(local), pgvector (compose), Azure AI Search (cloud). See ADR-011.

## Tracing

Every run is one OpenTelemetry trace:

```text
run (run id, target, state, total $, LLM calls)
├── step.indexing / step.planning / step.exploring / step.authoring / ...
│   ├── agent.<name> (tool calls, tokens, $, injection attempts)
│   │   ├── chat <model> (gen_ai.request.model, gen_ai.usage.*, proofline.cost_usd)
│   │   └── tool <name> (error flag)
│   └── sandbox.run (batch, selected tests, tests, failed)
```

Locally the spans go to Jaeger (`http://localhost:16686`, OTLP on :4318); on
Azure to Application Insights. Summing `proofline.cost_usd` by
`proofline.agent` gives the cost split per agent; by `proofline.run_id`, the
cost per run.

## Deployment on Azure

```mermaid
flowchart LR
    GH[GitHub Actions<br/>OIDC, no secret] -->|terraform apply<br/>after approval| RG
    subgraph RG[rg-proofline-dev]
      subgraph CAE[Container Apps environment, subnet with egress allowlist]
        API[API<br/>public HTTPS] --- W[Worker]
        W -->|ARM: start job| J[[Runner job<br/>one execution per batch]]
        J -->|internal ingress| SL[ShopLite]
        J -->|suite in, results out<br/>one-off token| API
      end
      W --> OAI[(Azure OpenAI)]
      W --> SR[(AI Search)]
      API & W --> PG[(PostgreSQL)]
      API & W --> KV[(Key Vault)]
      API & W -.traces.-> AI[(App Insights)]
    end
```

On Azure the worker has no Docker. runner-mcp packs the suite, uploads it to
the API with the sandbox token, and starts an execution of the runner job
through Azure Resource Manager (managed identity, *Container Apps Jobs
Operator* on that job only). The job downloads the suite with a one-off token,
runs pytest with the same guard plugin, and posts JUnit, the log and the
network violations back; the worker polls the API for the result. The subnet's
NSG allows only the Azure services Proofline uses (ADR-012,
[azure.md](azure.md)).

## Languages

The public pages are in English, French, German or Arabic; the app behind the
sign-in is in English. `web/i18n` decides on the server, so a page arrives in
its language: the visitor's choice (cookie `lang`), else the country of their
address, from a table shipped with Proofline, else `Accept-Language`.
`/?country=TN` shows what a visitor from there sees.

The English text in a template is the key of `fr.json`, `de.json` and
`ar.json`, and a test fails when a translation is missing or left over.
`scripts/build_country_table.py` rebuilds the country table from the internet
registries' public statistics.
