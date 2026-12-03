# Demo script (3 minutes)

A screen recording plan for the README video. Every step uses commands and
pages that exist in the repository; times are targets.

## Before recording

```bash
make up                                   # ShopLite, PostgreSQL, API :8090, worker, Jaeger :16686
uv run proofline bench serve B04 B07 B10  # ShopLite with three seeded bugs as `shoplite-demo`
```

Open four tabs: the terminal, `http://localhost:8090/review`, Jaeger at
`http://localhost:16686`, and [docs/results.md](results.md).

## 0:00 to 0:20: the problem

Slide or README header. "QA agents that prove what they find: Proofline reads
user stories and an OpenAPI spec, writes and runs API and UI tests in a
sandbox, triages failures, and asks a human before filing anything."

## 0:20 to 1:00: a run

```bash
uv run proofline run --target shoplite-demo
```

Show the state changes scrolling by: indexing, planning, exploring, authoring,
executing, triaging, reporting, then **awaiting approval**. Say that the
generated code only ever runs in a container that can reach the app and
nothing else.

## 1:00 to 1:40: the human gate

In the review page, open the run:

- a bug report for B07 (discount truncated instead of rounded) with steps,
  expected, actual and the failing test;
- an uncertain verdict the Triage Analyst sent to the human queue;
- the test pull request.

Edit one line of a report and approve it, reject another. Show that the
approved report appears under `runs/<id>/published/` (or as a GitHub issue),
and that the edited report needed a new approval: approvals are signed over the
exact content.

## 1:40 to 2:10: what it cost and why

Jaeger: open the run's trace. Point at the agent spans with token and dollar
attributes, and the MCP tool spans under them. The run's `report.md` shows the
same total and the traceability matrix (criterion → test → result).

## 2:10 to 2:45: does it work

`docs/results.md`: the benchmark table. Proofline finds 14 of 20 seeded bugs
with 3 false reports for $0.24; Schemathesis finds 2. Then the ablations:
without RAG it "finds" 19 by failing everywhere, with 45 false reports. That
is why the benchmark scores false reports next to bugs found.

## 2:45 to 3:00: where it runs

`infra/terraform` and the Azure portal resource group: Container Apps, the
runner as a Container Apps Job, Key Vault, OIDC from GitHub Actions, budget
alert. Close on the repository URL.
