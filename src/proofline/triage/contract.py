"""Code-first checks of a failed test's HTTP evidence against the API contract.

A test that called an endpoint the OpenAPI document does not have, or sent a
body the document's schema rejects, is a broken test, whatever the application
answered. These are facts code can establish, so no model decides them, and no
such failure becomes a bug report.
"""

from __future__ import annotations

import json
import operator
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from proofline.triage.rules import RuleVerdict

if TYPE_CHECKING:
    from proofline.runner.models import CaseResult, HttpExchange

METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


@dataclass(frozen=True)
class Operation:
    method: str
    template: str
    pattern: re.Pattern[str]
    spec: dict[str, Any]


def operations(openapi: dict[str, Any]) -> list[Operation]:
    found = []
    for template, item in (openapi.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        regex = "^" + re.sub(r"\\\{[^/]+?\\\}", "[^/]+", re.escape(template.rstrip("/"))) + "/?$"
        pattern = re.compile(regex)
        for method, spec in item.items():
            if method in METHODS and isinstance(spec, dict):
                found.append(Operation(method.upper(), template, pattern, spec))
    return found


def _resolve(openapi: dict[str, Any], schema: Any, depth: int = 0) -> dict[str, Any]:
    while isinstance(schema, dict) and "$ref" in schema and depth < 10:
        ref = str(schema["$ref"])
        if not ref.startswith("#/"):
            return {}
        node: Any = openapi
        for part in ref[2:].split("/"):
            node = node.get(part, {}) if isinstance(node, dict) else {}
        schema, depth = node, depth + 1
    return schema if isinstance(schema, dict) else {}


def body_problems(openapi: dict[str, Any], op: Operation, body: str) -> list[str]:
    """Top-level checks a validator would make: required fields, field types, and
    fields the schema does not have when it forbids extra ones."""
    content = (op.spec.get("requestBody") or {}).get("content") or {}
    media = content.get("application/json")
    if not isinstance(media, dict) or not body.strip():
        return []
    try:
        data = json.loads(body)
    except ValueError:
        return []  # not JSON, or cut short in the evidence: no judgement
    schema = _resolve(openapi, media.get("schema"))
    if schema.get("type") not in (None, "object") or not isinstance(data, dict):
        return []
    problems = []
    properties = schema.get("properties") or {}
    for name in schema.get("required") or []:
        if name not in data:
            problems.append(f"missing required field '{name}'")
    for name, value in data.items():
        if name not in properties:
            if schema.get("additionalProperties") is False:
                problems.append(f"field '{name}' is not in the schema")
            continue
        rule = _resolve(openapi, properties[name])
        expected = rule.get("type")
        allowed = _JSON_TYPES.get(expected) if isinstance(expected, str) else None
        wrong = allowed is not None and not isinstance(value, allowed)
        if wrong or (expected in ("integer", "number") and isinstance(value, bool)):
            problems.append(f"field '{name}' should be {expected}")
        else:
            problems += _limits(name, value, rule)
    return problems


def _limits(name: str, value: Any, rule: dict[str, Any]) -> list[str]:
    """Number and length limits the document states for a field."""
    if isinstance(value, bool):
        return []
    found = []
    if isinstance(value, int | float):
        for key, word, outside in (
            ("maximum", "at most", operator.gt),
            ("minimum", "at least", operator.lt),
            ("exclusiveMaximum", "below", operator.ge),
            ("exclusiveMinimum", "above", operator.le),
        ):
            limit = rule.get(key)
            # Older documents write exclusiveMinimum: true; that is not a limit itself.
            if isinstance(limit, bool) or not isinstance(limit, int | float):
                continue
            if outside(value, limit):
                found.append(f"field '{name}' is {value}, the limit is {word} {limit:g}")
    if isinstance(value, str) and value != "***":  # a masked secret has no length
        longest, shortest = rule.get("maxLength"), rule.get("minLength")
        if isinstance(longest, int) and len(value) > longest:
            found.append(f"field '{name}' is longer than {longest} characters")
        if isinstance(shortest, int) and len(value) < shortest:
            found.append(f"field '{name}' is shorter than {shortest} characters")
    return found


def _relative(exchange: HttpExchange, base_url: str) -> str:
    prefix = urlsplit(base_url).path.rstrip("/")
    path = exchange.path or urlsplit(exchange.url).path
    return path[len(prefix) :] or "/" if prefix and path.startswith(prefix) else path


def _guessed_page(path: str, status: int, known: str) -> RuleVerdict | None:
    """A browser test that opened an address nobody told it about, and got a 404."""
    if status != 404 or re.search(
        rf"(?<![\w/]){re.escape(path.rstrip('/') or '/')}(?![\w/-])", known
    ):
        return None
    return RuleVerdict(
        "test_bug",
        f"the test opened the page {path}, which neither the stories nor the site map "
        "mention (the application answered 404)",
    )


_STATUS_ASSERT = re.compile(r"assert (2\d\d) == (2\d\d)\b")


def _wrong_success(
    case: CaseResult, exchange: HttpExchange, on_path: list[Operation], criterion: str
) -> RuleVerdict | None:
    """The test wanted one success status, the application gave another, and the
    document says the application is right (200 expected from an operation that answers
    204). Not when the criterion itself names the status: then the two disagree, and
    that is for a person."""
    compared = _STATUS_ASSERT.search(case.message or "")
    if compared is None or int(compared.group(1)) != exchange.status:
        return None
    got, wanted = compared.groups()
    method = exchange.method.upper()
    op = next((op for op in on_path if op.method == method), None)
    documented = (op.spec.get("responses") or {}) if op else {}
    if got not in documented or wanted in documented or wanted in criterion:
        return None
    return RuleVerdict(
        "test_bug",
        f"the test expected {wanted} from {method} {exchange.path}, but the API description "
        f"says it answers {got}, which it did",
    )


def check(
    case: CaseResult,
    openapi: dict[str, Any],
    base_url: str,
    known_pages: str = "",
    criterion: str = "",
) -> RuleVerdict | None:
    exchange = case.last_exchange
    if exchange is None or exchange.status is None:
        return None
    path = _relative(exchange, base_url)
    if exchange.kind == "page":
        return _guessed_page(path, exchange.status, known_pages)
    ops = operations(openapi)
    if not ops:
        return None
    on_path = [op for op in ops if op.pattern.match(path)]
    method = exchange.method.upper()
    if exchange.status in (404, 405) and not on_path:
        return RuleVerdict(
            "test_bug",
            f"the test called {method} {path}, which is not in the API description "
            f"(the application answered {exchange.status})",
        )
    if exchange.status in (404, 405) and not any(op.method == method for op in on_path):
        documented = ", ".join(sorted({op.method for op in on_path}))
        return RuleVerdict(
            "test_bug",
            f"the test called {method} {path}, but the API description only has "
            f"{documented} there (the application answered {exchange.status})",
        )
    success = _wrong_success(case, exchange, on_path, criterion)
    if success is not None:
        return success
    if exchange.status in (400, 422):
        op = next((op for op in on_path if op.method == method), None)
        problems = body_problems(openapi, op, exchange.request_body) if op else []
        if problems:
            return RuleVerdict(
                "test_bug",
                f"the test sent {method} {path} with a body the API description rejects "
                f"({'; '.join(problems[:3])}), and the application answered {exchange.status}",
            )
    return None
