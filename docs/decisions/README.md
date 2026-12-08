# Architecture decision records

Short records of decisions that were not obvious, with the options considered
and the trade-offs accepted. Format: context → decision → consequences.

| ADR | Title | Status |
| --- | --- | --- |
| [001](ADR-001-toolchain.md) | Python 3.12, uv, ruff and mypy --strict | Accepted |
| [002](ADR-002-sandbox.md) | Two-layer sandbox: internal Docker network plus an in-process guard | Accepted |
| [003](ADR-003-seeded-bugs-as-patches.md) | Seeded bugs are patches with oracle tests; branches are generated | Accepted |
| [004](ADR-004-author-never-sees-results.md) | The Test Author never sees whether its tests pass; scoring replays one suite | Accepted |
| [005](ADR-005-state-machine-and-leases.md) | A hand-written state machine in PostgreSQL, with leases | Accepted |
| [006](ADR-006-mcp-tool-servers.md) | Agents use tools only through MCP servers with a scope fixed at launch | Accepted |
| [007](ADR-007-browser-exploration.md) | The browser runs in its own sandbox; tests use roles and names from an Explorer's site map | Accepted |
| [008](ADR-008-parallel-batches.md) | Parallel test batches are opt-in per target | Accepted |
| [009](ADR-009-signed-approvals.md) | Human approval is a signed token checked at the point of publication | Accepted |
| [010](ADR-010-triage-code-first.md) | Triage is decided by code first, by a model second, by a human last | Accepted |
| [011](ADR-011-hybrid-retrieval.md) | Hybrid retrieval over requirements, with one interface and three stores | Accepted |
| [012](ADR-012-azure-sandbox.md) | On Azure, the sandbox is a Container Apps Job in a subnet with no internet | Accepted |
| [013](ADR-013-terraform-and-bicep.md) | Terraform is the source of truth; Bicep for comparison on the runner job | Accepted |
| [014](ADR-014-multi-tenancy.md) | Organizations are separated in the database, at sign-in and on the network | Accepted |
| [015](ADR-015-sealed-sign-in.md) | Sign-in works without the server calling the identity provider | Accepted |
