"""Which organization the code is acting for.

Every row a customer owns carries an ``org_id``. The repository reads the scope
set here and enforces it twice: in the ORM (every query is filtered and every
new row is stamped, on SQLite and PostgreSQL) and, on PostgreSQL, with row-level
security under a role that cannot bypass it (migration 0005).

Scopes:

- an organization id: only that organization's rows exist;
- ``DENIED``: no organization's rows exist (web requests start here until the
  caller is authenticated);
- ``SYSTEM``: every organization's rows (the worker claiming queued runs,
  migrations, the CLI). The scope is ``SYSTEM`` when nothing set it, so tools
  and tests keep working; the API sets ``DENIED`` on every request first.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

SYSTEM = "*"
DENIED = ""
DEFAULT_ORG = "org_default"  # owns the targets in targets.yaml and pre-tenancy runs

_scope: ContextVar[str] = ContextVar("proofline_scope", default=SYSTEM)


class TenancyError(PermissionError):
    """A write without an organization, or across organizations."""


def scope() -> str:
    return _scope.get()


def org_id() -> str | None:
    """The organization being acted for; None in system scope."""
    value = _scope.get()
    return None if value == SYSTEM else value


def is_system() -> bool:
    return _scope.get() == SYSTEM


def enter(org: str) -> None:
    """Set the scope for the rest of the current task (one web request)."""
    _scope.set(org)


@contextmanager
def acting_for(org: str) -> Iterator[None]:
    token = _scope.set(org)
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def system() -> Iterator[None]:
    """Cross-organization access, for lookups that happen before a scope is known
    (a session cookie, an API key) and for the worker's claim loop."""
    with acting_for(SYSTEM):
        yield
