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
