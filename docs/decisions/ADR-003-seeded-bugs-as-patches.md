# ADR-003: Seeded bugs are patches with oracle tests; branches are generated

Status: accepted · 2026-11-30

## Context

The benchmark scores Proofline on bugs planted on purpose, so the right answer
is known. The plan called for one git branch per bug. Long-lived branches drift:
every change to ShopLite on `main` would need rebasing 20 branches, and nothing
would prove that a branch still contains a detectable bug.

## Decision

- Each bug is a small patch in `benchmark/bugs/<id>-<slug>.patch`, described in
  `benchmark/bugs.yaml` (story, acceptance criterion, type, files, description).
- Each bug lists **oracle tests**: tests from ShopLite's own suite that must fail
  when the patch is applied.
- `proofline bench check` copies ShopLite to a temporary folder, checks that all
  oracles pass on the clean copy, then applies each patch and checks that at
  least one of its oracles fails. It runs in CI, so a bug that stops applying or
  stops being detectable breaks the build.
- `proofline bench branches` (re)generates `bug/<id>-<slug>` branches from
  `main` through a temporary git worktree, for anyone who wants to browse a
  bug or point a preview environment at it.
- Proofline's agents never receive `bugs.yaml`, the patches or ShopLite's source:
  only `stories.yaml`, `openapi.json` and the URL.

## Consequences

- ShopLite can evolve on `main`; broken patches are caught immediately.
- "Seeded bug" has an operational definition: a change that ShopLite's own
  tests detect. This also keeps the benchmark honest about subtlety: some bugs
  (B07, rounding) are only visible on specific inputs.
- The patch format is tied to paths in the repository (`-p3` strips
  `a/benchmark/shoplite/`). Moving ShopLite means regenerating the patches.
