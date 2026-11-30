# ADR-005: A hand-written state machine in PostgreSQL, with leases

Status: accepted · 2026-11-30

## Context

A run takes minutes, calls a paid API dozens of times and starts containers.
Processes get restarted (deploys, `docker compose restart`, crashes). A run
must survive that without repeating paid work, and it must be cancellable.

Options considered:

1. **An agent framework's built-in graph and checkpointer** (LangGraph and
   similar). Fast to start; the state model and resume semantics belong to the
   framework, and the checkpoint is a serialised blob that is hard to query.
2. **A workflow engine** (Temporal, Celery chains). Durable and battle-tested;
   one more service to run, and it hides the orchestration logic I want to
   be able to explain line by line.
3. **A small explicit state machine whose state lives in ordinary tables**,
   driven by a worker that holds a lease.

## Decision

Option 3.

- `orchestrator/states.py` lists the states and the only allowed transitions;
  every transition is validated and written to `run_events`.
- Each state has one step function that is idempotent with respect to stored
  data (plan, per-story status, test files, execution result).
- Workers claim runs with a compare-and-set `UPDATE` on `lease_owner` and
  `lease_expires_at`, renew every lease/3 seconds, release on SIGTERM, and
  resume any run whose lease has expired.
- Spend is persisted per LLM call, and a resumed run's budget starts from the
  stored spend and the original start time, so caps hold across restarts.
- The same code runs on SQLite (local CLI, unit tests) and PostgreSQL (compose,
  Azure); a custom column type keeps datetimes UTC-aware on both.

## Consequences

- Resume granularity is one story: a story interrupted mid-authoring is redone
  (its partial workspace is wiped). That costs at most one story's tokens.
- No external workflow service; the orchestration is ~300 lines that unit tests
  drive through every state, including a simulated crash, a budget stop, a
  cancel and a graceful handover between workers.
- Horizontal scaling works (several workers, one run each), but there is no
  priority queue or fair scheduling yet.
