# ADR-006: Agents use tools only through MCP servers with a scope fixed at launch

Status: accepted · 2026-11-30

## Context

Tools are where an agent touches the world: files, containers, the app under
test. Two risks matter: a model (or text injected into what it reads) steering
a tool somewhere it should not go, and tool code that is hard to reuse outside
Proofline.

## Decision

- Proofline's tools are MCP servers built with the MCP Python SDK (2.x):
  `runner-mcp` (write, collect and run tests in the sandbox) and `specs-mcp`
  (search and read stories and the API contract).
- **Scope comes from the launcher, not from the model.** The worker starts one
  stdio subprocess per agent turn with the target, workspace and mode in its
  environment. Tool arguments never include a target, a path outside the
  workspace or a container option.
- **Least privilege by mode and allowlist.** `runner-mcp` in `author` mode
  exposes `write_test` and `check_tests`; in `executor` mode only `run_tests`.
  The engine also filters tools per agent, and the Test Author refuses any tool
  outside its list.
- **No credentials in tool processes.** Subprocesses inherit only `PATH`,
  `HOME`, Docker settings and `PROOFLINE_RUNNER_*`/`PROOFLINE_SANDBOX_*`
  variables; LLM keys are not passed (a unit test checks this). Their working
  directory is the workspace, so a stray `.env` is never read.
- Expected tool errors (policy refusals) are returned to the model as readable
  messages; unexpected exceptions are masked by the SDK.
- Tests use the same servers in-process (`mcp.Client(server)`), with a fake
  sandbox, so the agent → MCP → tool path is covered without Docker.

## Consequences

- Starting a subprocess per agent turn costs about a second; negligible next
  to model latency.
- The same servers can be used by any MCP client (an IDE assistant, another
  agent system) with the same guarantees.
- The browser tools (Microsoft's Playwright MCP, week 4) will run as a separate
  container on the sandbox network, following the same rule: scope fixed at
  launch.
