# ADR-012: On Azure, the sandbox is a Container Apps Job in a subnet with no internet

Status: accepted · 2026-11-30

## Context

Locally, generated tests run in a hardened Docker container on an internal
network (ADR-002). Azure Container Apps offers no Docker socket, so the same
guarantee (run untrusted code, reach only the app under test) needs a cloud
equivalent that stays cheap when idle.

## Decision

- **Two Container Apps environments in one VNet.** *control* (API, worker) has
  internet access for Azure OpenAI and GitHub. *sandbox* (ShopLite, the runner
  job) sits in a subnet whose NSG allows outbound traffic only to the VNet, the
  platform's own service tags (registry, identity, monitoring) and the
  control environment's static IP on 443. Everything else is denied.
- **The runner is a Container Apps Job** (manual trigger, 900 s timeout, no
  retries). `runner-mcp` selects the `aca` backend: it uploads the gzipped suite
  to the API with a sandbox token, starts one execution through Azure Resource
  Manager with the control identity (allowed to start that job and nothing else
  in the sandbox), and polls the API for the result.
- **The job's only credential is a one-off runner token** (hashed in the
  database) that allows one suite download and one result upload for that job.
  Inside, pytest runs with the same sandbox plugin as locally (network guard,
  fixtures, read-only mode).
- `runner-mcp` gets neither database credentials nor the API token; the API
  stores suites and results in `sandbox_jobs`.

## Consequences

- Idle cost is zero: jobs are billed per execution second.
- An execution takes 20–60 s to start, versus about 1 s for Docker locally.
- Container Apps does not offer a read-only root filesystem or dropped
  capabilities; the boundary on Azure is the network (NSG) plus a non-root user
  and a fresh replica per execution. This is weaker than the local sandbox and
  is listed in docs/security.md.
- The Explorer (Playwright MCP) is not deployed on Azure yet: it would need to
  run in the sandbox environment and be reachable from the worker across
  environments. UI tests on Azure are written from the stories
  (`explore: false`); exploration runs locally.
