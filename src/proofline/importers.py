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

_NUMBERED = re.compile(r"\d{1,3}[.)]")
_JIRA_HEADING = re.compile(r"h[1-6]\.")
_GHERKIN_WORDS = ("given", "when", "then", "and", "but")


def _heading_text(line: str) -> str | None:
    """The text of a heading line (Markdown, Jira wiki markup or bold), else None."""
    text = line.strip()
    if text.startswith("#") and text.lstrip("#").startswith(" "):
        return text.lstrip("#").strip()
    if _JIRA_HEADING.match(text[:3]):
        return text[3:].strip()
    if text.startswith(("**", "__")) and text.rstrip(":").endswith(("**", "__")):
        return text.strip("*_: ")
    return None


def _is_criteria_heading(line: str) -> bool:
    text = _heading_text(line)
    if text is None:
        text = line.strip()
    return text.strip("*_: ").lower() == "acceptance criteria"


def _bullet(line: str) -> str | None:
    """The text of a list item (-, *, •, +, Jira #, 1. or 1)), checkbox marks removed."""
    text = line.strip()
    for mark in ("- [ ] ", "- [x] ", "- [X] ", "* [ ] ", "* [x] "):
        if text.startswith(mark):
            return text[len(mark) :].strip()
    if text[:2] in ("- ", "* ", "• ", "+ ", "# "):
        item = text[2:].strip()
    elif (number := _NUMBERED.match(text)) and text[number.end() : number.end() + 1] == " ":
        item = text[number.end() :].strip()
    else:
        return None
    for mark in ("[ ] ", "[x] ", "[X] "):
        item = item.removeprefix(mark)
    return item or None


def _checkbox(line: str) -> str | None:
    text = line.strip()
    for mark in ("- [ ] ", "- [x] ", "- [X] ", "* [ ] ", "* [x] "):
        if text.startswith(mark):
            return text[len(mark) :].strip()
    return None


class StoryImportError(ValueError):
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
    text = re.sub(r"\{[a-z]{1,20}(?::[^}]{0,100})?\}", "", text)  # Jira {code}, {color:red}
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split()).strip(" .") + ("." if text.strip() else "")


def criteria_of(body: str) -> list[str]:
    lines = body.replace("\r\n", "\n").split("\n")
    found: list[str] = []
    inside = False
    for line in lines:
        if _is_criteria_heading(line):
            inside = True
            continue
        if not inside:
            continue
        item = _bullet(line)
        if item is not None:
            found.append(_clean(item))
        elif _heading_text(line) is not None:
            inside = False
    if not found:
        found = [_clean(item) for line in lines if (item := _checkbox(line))]
    if not found:
        found = _gherkin(lines)
    return [c for c in found if len(c) > 3][:20]


def _gherkin(lines: list[str]) -> list[str]:
    """Each scenario (Given … When … Then …) becomes one criterion."""
    scenarios: list[list[str]] = []
    for line in lines:
        word, _, rest = line.strip().partition(" ")
        word = word.lower()
        if word not in _GHERKIN_WORDS or not rest.strip():
            continue
        if word == "given" or not scenarios:
            scenarios.append([])
        scenarios[-1].append(f"{word.capitalize()} {rest.strip()}")
    return [_clean(", ".join(s)) for s in scenarios if any(p.startswith("Then") for p in s)]


def story_of(issue: Issue) -> str:
    for line in issue.body.split("\n"):
        lower = line.lower()
        start = lower.find("as a")
        if start != -1 and "i want" in lower[start:]:
            return _clean(line[start:])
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
        raise StoryImportError(
            "A GitHub export is a JSON list: gh issue list --json number,title,body"
        )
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
        raise StoryImportError("The file is empty.")
    if filename.lower().endswith(".json") or text[0] in "[{":
        try:
            return "GitHub Issues", _github(json.loads(text))
        except json.JSONDecodeError as exc:
            raise StoryImportError(f"Not valid JSON: {exc.msg} (line {exc.lineno}).") from exc
    rows = list(csv.DictReader(io.StringIO(text)))
    header = {h.strip() for h in (rows[0].keys() if rows else [])}
    if {"Issue key", "Summary"} <= header:
        return "Jira", _jira(rows)
    if {"ID", "Title"} <= header:
        return "Linear", _linear(rows)
    raise StoryImportError(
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
        raise StoryImportError(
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
