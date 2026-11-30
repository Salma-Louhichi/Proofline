# Results

Every benchmark run is recorded here with its configuration, so numbers can be
compared over time and every prompt change comes with a measurement.

How to read the columns:

- **Bugs found**: seeded bugs where at least one generated test passes on the
  clean app and fails on the bug's variant (`proofline bench score`).
- **False alarms**: generated tests that fail on the clean app. Triage (week 5)
  is meant to classify these as test bugs before anything reaches a human.
- **Validity**: generated tests that pass on the clean app.
- **Coverage**: acceptance criteria with at least one passing test, out of 37.
- **Cost / minutes**: the whole generation run (planning, authoring, collection
  checks, execution). Replaying the suite against the bug variants costs no LLM
  tokens.

## 2026-11-30: MVP (API tests only), ShopLite, 8 seeded bugs

Prompts `planner.v1`, `author.v1`. Azure OpenAI (France Central, Global
Standard). One run per configuration, so treat these as first data points, not
averages.

| Configuration | Bugs found | False alarms | Validity | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-5-mini, reasoning effort low | **8 / 8** | 1 | 34/35 (97%) | 34/37 | $0.090 | 2.2 |
| gpt-4.1-mini, temperature 0 | 7 / 8 | 3 | 36/39 (92%) | 33/37 | $0.070 | 1.7 |

Full reports: [gpt-5-mini](results/2026-11-30/gpt-5-mini.md),
[gpt-4.1-mini](results/2026-11-30/gpt-4.1-mini.md).

What this does and does not show:

- The first 8 bugs are direct violations of a stated acceptance criterion, and
  each criterion names the exact behaviour. They are the easy end of the
  benchmark. The next 12 (week 4) include UI, permission edge cases, time zones
  and regressions in error handling.
- gpt-4.1-mini missed B05 (order history leaking other users' orders): its test
  for AC-10.1 only checked the order of one user's own orders.
- Every false alarm so far is a test bug, for example expecting stock to be
  restored to "stock + quantity" when the stock was read after checkout. These
  are what the rerun and triage steps exist to catch.
- Uncovered criteria are the UI-only ones (AC-02.4, AC-09.5, …), which the
  API-only MVP plans but does not run.

## 2026-11-30: v0.2.0 engine, resumed run (`author.v2`)

Same model and benchmark, run through the new engine with the Author using MCP
tools (`author.v2`), and restarted mid-authoring with `docker compose restart
worker`.

| Configuration | Bugs found | False alarms | Validity | Coverage | $ per run | Minutes |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-5-mini, `author.v2`, resumed once | 7 / 8 | 3 | 30/33 (91%) | 30/37 | $0.083 | 2.6 |

Full report: [gpt-5-mini-author-v2-resumed](results/2026-11-30/gpt-5-mini-author-v2-resumed.md).

- The miss (B08, unknown product returns 500) is a planning decision, not an
  authoring one: AC-04.2 names both an API 404 and a UI error page, and this
  time the Planner typed its case as `ui`, which the API-only MVP does not run.
  In the first run it was typed `api` and caught B08. UI tests (week 4) cover
  it either way; a planner rule to split mixed criteria into one API and one UI
  case is noted for `planner.v2`.
- Two runs of the same configuration gave 8/8 and 7/8: single runs are noisy.
  The weekly benchmark (week 6) will report the mean and spread over several
  runs.
