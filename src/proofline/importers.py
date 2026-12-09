"""User stories imported from the tools teams already write them in.

Exports, not API calls: a Jira CSV export, a Linear CSV export, or GitHub
issues as JSON (``gh issue list --json number,title,body --limit 200``). They
work wherever Proofline runs, including without internet egress, and the
result is shown for review before anything is saved.

Acceptance criteria are found by code, not guessed by a model: the bullet or
numbered lines under an "Acceptance criteria" heading (Markdown, Jira wiki
markup or bold text), checklist items, or Given/When/Then lines. An issue with
none is skipped and listed, since a story without criteria cannot be tested.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field

import yaml

MAX_STORIES = 99  # story ids are US-01 … US-99

_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*|h[1-6]\.\s*|\*{1,2}|_{1,2})?\s*acceptance\s+criteria\s*:?\s*(?:\*{1,2}|_{1,2})?\s*:?\s*$",
    re.IGNORECASE,
)
_NEXT_HEADING = re.compile(r"^\s*(?:#{1,6}\s+|h[1-6]\.\s+|\*\*[^*]+\*\*\s*:?\s*$)")
_BULLET = re.compile(r"^\s*(?:[-*•+#]|\d+[.)]|\[[ xX]\]|- \[[ xX]\])\s+(?:\[[ xX]\]\s+)?(.+)$")
_CHECKBOX = re.compile(r"^\s*[-*]\s+\[[ xX]\]\s+(.+)$")
_GHERKIN = re.compile(r"^\s*(given|when|then|and|but)\b\s*(.+)$", re.IGNORECASE)
_STORY = re.compile(r"\bas an?\b.+\bi want\b.+", re.IGNORECASE)


class ImportError_(ValueError):  # noqa: N801 (ImportError is a builtin)
    """The file is not an export this importer understands (the message says why)."""


@dataclass
class Issue:
    key: str
    title: str
    body: str


@dataclass
class Imported:
    source: str
    yaml_text: str
    stories: int
    criteria: int
    skipped: list[str] = field(default_factory=list)


def _clean(text: str) -> str:
    text = re.sub(r"\{[a-z]+(?::[^}]*)?\}", "", text)  # Jira {code}, {color:red}
    text = re.sub(r"\*\*|__|`", "", text)
    return " ".join(text.split()).strip(" .") + ("." if text.strip() else "")


def criteria_of(body: str) -> list[str]:
    lines = body.replace("\r\n", "\n").split("\n")
    found: list[str] = []
    inside = False
    for line in lines:
        if _HEADING.match(line):
            inside = True
            continue
        if inside:
            if _NEXT_HEADING.match(line) and not _BULLET.match(line):
                inside = False
                continue
            bullet = _BULLET.match(line)
            if bullet:
                found.append(_clean(bullet.group(1)))
    if not found:
        found = [_clean(m.group(1)) for line in lines if (m := _CHECKBOX.match(line))]
    if not found:
        found = _gherkin(lines)
    return [c for c in found if len(c) > 3][:20]


def _gherkin(lines: list[str]) -> list[str]:
    """Each scenario (Given … When … Then …) becomes one criterion."""
    scenarios: list[list[str]] = []
    for line in lines:
        match = _GHERKIN.match(line)
        if not match:
            continue
        word = match.group(1).lower()
        if word == "given" or not scenarios:
            scenarios.append([])
        scenarios[-1].append(f"{word.capitalize()} {match.group(2).strip()}")
    return [_clean(", ".join(s)) for s in scenarios if any(p.startswith("Then") for p in s)]


def story_of(issue: Issue) -> str:
    for line in issue.body.split("\n"):
        if _STORY.search(line):
            return _clean(re.sub(r"^\s*[-*#>]+\s*", "", line))
    return _clean(f"As a user, I want {issue.title[0].lower()}{issue.title[1:]}")


# -- the three export formats -----------------------------------------------------------


def _jira(rows: list[dict[str, str]]) -> list[Issue]:
    issues = []
    for row in rows:
        criteria = next(
            (v for k, v in row.items() if k and "acceptance criteria" in k.lower() and v), ""
        )
        body = row.get("Description", "")
        if criteria:
            body += "\n\nh3. Acceptance criteria\n" + criteria
        issues.append(Issue(row.get("Issue key", ""), row.get("Summary", ""), body))
    return issues


def _linear(rows: list[dict[str, str]]) -> list[Issue]:
    return [Issue(r.get("ID", ""), r.get("Title", ""), r.get("Description", "")) for r in rows]


def _github(data: object) -> list[Issue]:
    if not isinstance(data, list):
        raise ImportError_("A GitHub export is a JSON list: gh issue list --json number,title,body")
    issues = []
    for item in data:
        if isinstance(item, dict) and item.get("title"):
            number = item.get("number")
            key = f"#{number}" if number is not None else ""
            issues.append(Issue(key, str(item["title"]), str(item.get("body") or "")))
    return issues


def parse(filename: str, content: str) -> tuple[str, list[Issue]]:
    text = content.lstrip("﻿").strip()
    if not text:
        raise ImportError_("The file is empty.")
    if filename.lower().endswith(".json") or text[0] in "[{":
        try:
            return "GitHub Issues", _github(json.loads(text))
        except json.JSONDecodeError as exc:
            raise ImportError_(f"Not valid JSON: {exc.msg} (line {exc.lineno}).") from exc
    rows = list(csv.DictReader(io.StringIO(text)))
    header = {h.strip() for h in (rows[0].keys() if rows else [])}
    if {"Issue key", "Summary"} <= header:
        return "Jira", _jira(rows)
    if {"ID", "Title"} <= header:
        return "Linear", _linear(rows)
    raise ImportError_(
        "Not a known export. Use Jira's CSV export (Issue key, Summary, Description), "
        "Linear's CSV export (ID, Title, Description), or GitHub issues as JSON."
    )


def import_stories(filename: str, content: str, app: str) -> Imported:
    source, issues = parse(filename, content)
    stories: list[dict[str, object]] = []
    skipped: list[str] = []
    for issue in issues:
        label = f"{issue.key} {issue.title}".strip()
        criteria = criteria_of(issue.body)
        if not criteria:
            skipped.append(f"{label}: no acceptance criteria found")
            continue
        if len(stories) == MAX_STORIES:
            skipped.append(f"{label}: more than {MAX_STORIES} stories")
            continue
        n = len(stories) + 1
        title = f"{issue.key}: {issue.title}" if issue.key else issue.title
        stories.append(
            {
                "id": f"US-{n:02d}",
                "title": title.strip()[:200],
                "story": story_of(issue),
                "acceptance_criteria": [
                    {"id": f"AC-{n:02d}.{i}", "text": text}
                    for i, text in enumerate(criteria, start=1)
                ],
            }
        )
    total = sum(len(s["acceptance_criteria"]) for s in stories)  # type: ignore[arg-type,misc]
    if not stories:
        raise ImportError_(
            f"{len(issues)} issue(s) read from the {source} export, but none has acceptance "
            "criteria. Add a heading 'Acceptance criteria' with one bullet per rule."
        )
    header = (
        f"# Imported from {source}. Review the criteria: each one becomes at least one test.\n"
        "# Add test_data (test accounts, a reset endpoint) if your tests need it.\n"
    )
    body = yaml.safe_dump(
        {"app": app or "My application", "stories": stories},
        sort_keys=False,
        allow_unicode=True,
        width=100,
    )
    return Imported(
        source=source,
        yaml_text=header + body,
        stories=len(stories),
        criteria=total,
        skipped=skipped,
    )
