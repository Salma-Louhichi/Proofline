# ADR-012: On Azure, the sandbox is a Container Apps Job behind a subnet that blocks the internet

Status: accepted · 2026-12-01 (revised after the first deployment)

## Context

Locally, generated tests run in a hardened Docker container on an internal
network (ADR-002). Azure Container Apps offers no Docker socket, so the cloud
needs its own way to run untrusted code that reaches only what it must, and
stays cheap when idle.

The first design used two Container Apps environments: an internet-facing
control plane and a sandbox with no internet. The Azure for Students
subscription refused it: **one Container Apps environment per subscription**
(`MaxNumberOfGlobalEnvironmentsInSubExceeded`).

## Decision

- **One environment, one subnet, egress allowlist.** API, worker, the app under
  test and the runner job share a VNet-integrated environment. The subnet's NSG
  denies the internet and allows only the Azure service tags Proofline uses:
  Azure OpenAI (`CognitiveServicesFrontend`), AI Search, Key Vault, PostgreSQL
  (`Sql`, 5432), and the platform (registry, identity, monitoring).
- **The runner is a Container Apps Job** (manual trigger, 900 s timeout, no
  retries). `runner-mcp` selects the `aca` backend: it uploads the gzipped suite
  to the API with a sandbox token, starts one execution through Azure Resource
  Manager with the control identity (allowed to start that job), and polls the
  API for the result. The job reaches the API and the target by their internal
  app names.
- **The job holds no useful credential.** Its identity can only pull images; its
  one-off runner token allows one suite download and one result upload. Inside,
  pytest runs with the same plugin as locally, which fails and logs any
  connection outside the target's host and port.

## Consequences

- Idle cost is zero; executions are billed per second and take 20–60 s to start.
- **Weaker than the local sandbox, said plainly:** test code could open
  connections to the allowed Azure services (it has no credentials for them),
  and Container Apps offers no read-only root filesystem or dropped
  capabilities. The local Docker sandbox remains the reference for untrusted
  workloads; a dedicated environment (a paid subscription) would restore the
  two-environment design, which is kept in the git history.
- No internet egress means the GitHub tracker cannot reach GitHub from Azure:
  there, approved items are published by the local tracker backend (files).
  GitHub publishing works from a local or CI worker.
- The Explorer (Playwright MCP in Docker) is not available on Azure; UI tests
  there are written from the stories (`explore: false`). The worker decides this,
  since only it knows its sandbox; a page address the test guessed is then a
  broken test, not a bug.
