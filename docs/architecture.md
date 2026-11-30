# Architecture

Status: v0.3.0 (API and UI tests; triage and approvals are on the roadmap).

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
    queued --> planning
    planning --> exploring: plan saved
    exploring --> authoring: site map saved (skipped without UI cases)
    authoring --> executing: every story done or failed
    executing --> reporting: results saved
    reporting --> completed
    queued --> cancelled
    planning --> cancelled
    exploring --> cancelled
    authoring --> cancelled
    executing --> cancelled
    planning --> stopped: budget cap
    exploring --> stopped: budget cap
    authoring --> stopped: budget cap
    planning --> failed: unexpected error
    exploring --> failed
    authoring --> failed
    executing --> failed
    reporting --> failed
    completed --> [*]
    cancelled --> [*]
    stopped --> [*]
    failed --> [*]
```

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
| `test_files` | generated modules (path, content); the source of truth for execution |

Migrations: Alembic (`proofline db upgrade`). A unit test fails if the models
and the migrations ever differ.

## Interfaces

| Interface | Commands / routes |
| --- | --- |
| CLI | `proofline run`, `worker`, `api`, `runs list`, `runs cancel`, `db upgrade`, `bench check/score/branches`, `sandbox run`, `targets list` |
| REST | `POST /api/runs`, `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/results`, `GET /api/runs/{id}/report`, `POST /api/runs/{id}/cancel`, `GET /api/health` |
| MCP | runner-mcp: `write_test`, `check_tests` (author) / `run_tests` (executor, parallel batches per target); specs-mcp: `search_specs`, `get_story`, `get_openapi`; Playwright MCP (Explorer): navigation, snapshots, clicks, typing, forms |
