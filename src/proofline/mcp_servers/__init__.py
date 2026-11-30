"""Proofline's own MCP servers.

- runner: the only way generated code is executed (sandboxed containers).
- specs: search and read the requirements and the API contract.

Each server is started with its scope fixed by environment variables (target,
workspace, mode), so a model can call tools but cannot change what they act on.
"""
