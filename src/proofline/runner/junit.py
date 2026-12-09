"""Parse pytest JUnit XML.

The XML file is written inside the sandbox, so generated code could tamper with
it. It is parsed with ``defusedxml`` (no entity expansion, no external entities),
and size limits are applied before and after parsing.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from defusedxml import ElementTree
from pydantic import ValidationError

from proofline.runner.models import CaseResult, HttpExchange, Outcome

if TYPE_CHECKING:
    from pathlib import Path
    from xml.etree.ElementTree import Element

MAX_XML_BYTES = 20 * 1024 * 1024
MAX_TEXT_CHARS = 4000


class JUnitError(ValueError):
    """The report is missing, too large or malformed."""


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.strip()
    if len(text) > MAX_TEXT_CHARS:
        return text[:MAX_TEXT_CHARS] + "\n… [truncated]"
    return text or None


def _case(element: Element) -> CaseResult:
    name = element.get("name", "")
    classname = element.get("classname", "")
    outcome, message, details = Outcome.PASSED, None, None
    for tag, kind in (
        ("failure", Outcome.FAILED),
        ("error", Outcome.ERROR),
        ("skipped", Outcome.SKIPPED),
    ):
        child = element.find(tag)
        if child is not None:
            outcome, message, details = kind, child.get("message"), child.text
            break
    try:
        duration = float(element.get("time", "0") or 0)
    except ValueError:
        duration = 0.0
    return CaseResult(
        http=_http(element),
        node_id=f"{classname}::{name}" if classname else name,
        name=name,
        classname=classname,
        outcome=outcome,
        duration_s=duration,
        message=_clip(message),
        details=_clip(details),
    )


def _http(element: Element) -> list[HttpExchange]:
    """The ``proofline.http`` evidence the sandbox attached to a failed test, if any.
    Malformed evidence is dropped, never trusted."""
    for prop in element.iter("property"):
        if prop.get("name") != "proofline.http":
            continue
        try:
            items = json.loads(prop.get("value") or "[]")
            return [HttpExchange.model_validate(x) for x in items[-5:]]
        except (ValueError, TypeError, ValidationError):
            return []
    return []


def parse_junit_xml(text: str) -> list[CaseResult]:
    if len(text.encode()) > MAX_XML_BYTES:
        raise JUnitError("JUnit report is larger than the 20 MB limit")
    try:
        root = ElementTree.fromstring(text)
    except Exception as exc:  # defusedxml raises several exception types
        raise JUnitError(f"JUnit report is not valid XML: {exc}") from exc
    return [_case(element) for element in root.iter("testcase")]


def parse_junit_file(path: Path) -> list[CaseResult]:
    if not path.is_file():
        raise JUnitError(f"JUnit report not found: {path}")
    if path.stat().st_size > MAX_XML_BYTES:
        raise JUnitError("JUnit report is larger than the 20 MB limit")
    return parse_junit_xml(path.read_text(encoding="utf-8", errors="replace"))
