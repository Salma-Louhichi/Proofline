# ADR-002: Two-layer sandbox, an internal Docker network plus an in-process guard

Status: accepted · 2026-11-30

## Context

Proofline runs tests that a language model wrote, against an app that may serve
hostile content. Generated code must not reach anything but the app under test,
must not persist anything, and must not run forever. The same design has to run
on a laptop, in GitHub Actions, and later as Azure Container Apps Jobs.

Options considered:

1. **Run pytest in-process or in a subprocess on the host.** Fast, but offers no
   isolation at all.
2. **Docker container with a network allowlist via an egress proxy** (Squid or
   Envoy with a host allowlist). Precise, but adds a component and only covers
   HTTP clients that honour proxy settings.
3. **Docker container on an `internal` network that contains only the app**,
   plus a pytest plugin that checks every DNS lookup and `connect()`.
4. **gVisor or Firecracker microVMs.** Stronger isolation; not available on
   Docker Desktop for macOS or on Azure Container Apps.

## Decision

Option 3.

- **Layer 1, the boundary**: the runner container joins only the
  `proofline-sandbox` network, created with `internal: true`. Docker gives that
  network no gateway, so packets to any other address have no route, even from
  raw C-level sockets. The app under test is attached to it under its
  registered host name.
- **Layer 2, the explanation**: the `proofline_sandbox` pytest plugin patches
  `socket.getaddrinfo`, `socket.connect` and `connect_ex`. A blocked call fails
  immediately with "connection to X is not allowed", and is appended to
  `network-violations.jsonl`, which becomes evidence during triage ("this test
  failed because it called a third-party host", an environment or test bug, not
  a product bug).
- The container itself is hardened: non-root, read-only root filesystem, all
  capabilities dropped, `no-new-privileges`, CPU, memory and PID limits, `noexec`
  tmpfs, tests mounted read-only, killed on timeout, removed after the run.
- The host-side launcher builds the `docker run` command as a pure function, so
  every flag is asserted by unit tests; integration tests prove the behaviour
  against the real image.

## Consequences

- No extra proxy service; the same pattern maps to Azure (a Container Apps Job
  in a subnet whose network security group only allows the target).
- Layer 2 can be undone by malicious test code. That is accepted: it is not the
  boundary, and the write-scope guardrail stops generated code from shipping a
  `conftest.py` that would load before it.
- Tests can reach every port of the app's container on the sandbox network, not
  just the registered one. That is acceptable for a disposable test environment.
- Revisit with gVisor (`--runtime=runsc`) if Proofline ever runs untrusted
  tenants' code on shared hosts.
