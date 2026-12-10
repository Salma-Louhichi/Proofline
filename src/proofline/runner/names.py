"""Find names a test module uses but never defines, without running it.

Collecting a test imports it, so a missing import at the top is caught; a name
used inside a function is only looked up when the test runs. The usual case is
a helper that uses a fixture (``api``, ``auth_api``) it was never given.
"""

from __future__ import annotations

import ast
import builtins
import symtable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

KNOWN = frozenset(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__"}


def _scopes(table: symtable.SymbolTable) -> Iterator[symtable.SymbolTable]:
    yield table
    for child in table.get_children():
        yield from _scopes(child)


def undefined_names(source: str) -> list[tuple[str, int]]:
    """(name, first line using it), in order. Empty when the code does not parse:
    the collection reports syntax errors better."""
    try:
        tree = ast.parse(source)
        top = symtable.symtable(source, "test", "exec")
    except (SyntaxError, ValueError):
        return []
    nodes = list(ast.walk(tree))
    if any(isinstance(n, ast.ImportFrom) and n.names[0].name == "*" for n in nodes):
        return []  # anything could come from there
    scopes = list(_scopes(top))
    defined = set(KNOWN)
    for scope in scopes:
        for symbol in scope.get_symbols():
            here = symbol.is_assigned() or symbol.is_imported() or symbol.is_namespace()
            if here and (scope is top or symbol.is_declared_global()):
                defined.add(symbol.get_name())
    missing = {
        symbol.get_name()
        for scope in scopes
        for symbol in scope.get_symbols()
        if symbol.is_referenced()
        and (scope is top or symbol.is_global())
        and symbol.get_name() not in defined
    }
    lines: dict[str, int] = {}
    for node in nodes:
        if isinstance(node, ast.Name) and node.id in missing:
            lines[node.id] = min(node.lineno, lines.get(node.id, node.lineno))
    return sorted(lines.items(), key=lambda item: item[1])
