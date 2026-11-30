# ADR-004: The Test Author never sees whether its tests pass; scoring replays one suite

Status: accepted · 2026-11-30

## Context

The Test Author writes tests against an application that may be buggy. If it
can run its tests and see failures, the natural "fix" for a failing test is to
change the assertion until it passes, which encodes the bug as the expected
behaviour. Generic code agents do exactly this.

The benchmark also needs to know which bugs a suite detects without paying for
a new generation run per bug.

## Decision

1. The Author has two tools: `write_test` and `check_tests`. `check_tests` runs
   `pytest --collect-only` in the sandbox: it reports syntax, import and fixture
   errors, but never pass or fail. Expected values must come from the acceptance
   criteria and the spec, which the prompt says explicitly.
2. Pass or fail is judged after authoring, by execution, and (from week 5) by
   deterministic reruns and the Triage Analyst. A test that fails because the
   *test* is wrong is repaired there, with the evidence of the failure, and the
   repair loop is capped at 3 attempts.
3. `proofline bench score` replays one generated suite against a fresh
   container of the clean app and one container per seeded bug. A bug counts as
   detected only through tests that pass on the clean app. Tests failing on the
   clean app are reported as false alarms and never count as detections.

## Consequences

- Generation is paid once per configuration (about $0.07–0.09 for ShopLite);
  scoring 8 bugs takes under a minute and costs nothing.
- Some generated tests are wrong on the first try (1–3 of 35–39 so far). That is
  visible in the numbers instead of hidden by self-correction against the app.
- Detection is measured per bug against a clean baseline, so a suite that fails
  everywhere scores zero, not 100%.
