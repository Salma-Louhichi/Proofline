# ADR-010: Triage is decided by code first, by a model second, by a human last

Status: accepted · 2026-11-30

## Context

A failing generated test is a product bug, a test bug, flakiness or an
environment problem. Asking a model about every failure is slow, costs money,
and lets the model "explain away" flakiness.

## Decision

1. **Reruns** (no model): every new failure is rerun 3 times in the sandbox, all
   failures of a run in one batch per round. Any pass means flaky.
2. **Rules** (no model): a test that tried to reach a host outside the
   allowlist is a test bug; a test that could not reach the app at all is an
   environment problem.
3. **Triage Analyst** for consistent failures: product bug or test bug, with a
   confidence. Below 0.7 the failure goes to a human queue.
4. **Repair loop** for test bugs: the Test Author rewrites the module (it may fix
   mechanics but not expected values from the criteria), the test is rerun,
   and if it still fails it is triaged again; at most 3 attempts per test.
5. **Bug Reporter** for product bugs, with steps, expected, actual, evidence,
   screenshots, and duplicate detection against the run's other reports. The
   report body is assembled by code, so every report has the same shape.

Every verdict records who decided it (`rules`, `analyst`, `human:<name>`).

## Consequences

- Flakiness is measured, not guessed, and costs no tokens.
- Triage accuracy can be scored automatically on the benchmark: on a bug
  variant, a failure that also happens on the clean app is a test bug by
  definition.
- Repairs cost tokens and time; the cap (3) and the rule against changing
  criterion values keep the loop from rewriting a test until it passes.
