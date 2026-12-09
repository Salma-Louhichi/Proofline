"""Stories imported from Jira, Linear and GitHub exports, criteria found by code."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import yaml

from idp import SAME, FakeIdP, new_org, sso_app, web_client
from proofline.importers import StoryImportError, criteria_of, import_stories
from proofline.specs import StorySet
from proofline.wiring import App


def _csv(rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


JIRA = _csv(
    [
        {
            "Issue key": "SHOP-12",
            "Summary": "Apply a discount code",
            "Description": "As a shopper, I want to apply a code so that I pay less.\n\n"
            "h3. Acceptance criteria\n# SAVE10 takes 10% off the subtotal\n"
            "# An unknown code is rejected with 404\n\nh3. Notes\nnothing",
            "Custom field (Acceptance Criteria)": "",
        },
        {
            "Issue key": "SHOP-13",
            "Summary": "Refactor the cart service",
            "Description": "Tech debt, no user-visible change.",
            "Custom field (Acceptance Criteria)": "",
        },
        {
            "Issue key": "SHOP-14",
            "Summary": "Remove a cart line",
            "Description": "",
            "Custom field (Acceptance Criteria)": "* DELETE removes the line\n* A missing line is 404",
        },
    ]
)
LINEAR = _csv(
    [
        {
            "ID": "ENG-7",
            "Title": "Log in",
            "Description": "## Acceptance criteria\n- [ ] Valid credentials return a token\n"
            "- [x] A wrong password returns 401\n",
        }
    ]
)
GITHUB = json.dumps(
    [
        {
            "number": 41,
            "title": "Checkout reduces stock",
            "body": "Given a cart with 2 mugs\nWhen I check out\nThen the stock drops by 2\n\n"
            "Given an empty cart\nWhen I check out\nThen I get 422",
        },
        {"number": 42, "title": "Docs typo", "body": "fix it"},
    ]
)


@pytest.mark.parametrize(
    ("name", "content", "source", "stories", "criteria"),
    [
        ("jira.csv", JIRA, "Jira", 2, 4),
        ("linear.csv", LINEAR, "Linear", 1, 2),
        ("issues.json", GITHUB, "GitHub Issues", 1, 2),
    ],
)
def test_exports_become_valid_story_files(
    name: str, content: str, source: str, stories: int, criteria: int
) -> None:
    result = import_stories(name, content, "Shop")
    assert result.source == source
    assert (result.stories, result.criteria) == (stories, criteria)
    parsed = StorySet.model_validate(yaml.safe_load(result.yaml_text))  # the app's own check
    assert parsed.app == "Shop"
    assert parsed.stories[0].id == "US-01"
    assert parsed.stories[0].acceptance_criteria[0].id == "AC-01.1"


def test_details_are_kept_and_untestable_issues_are_listed() -> None:
    result = import_stories("jira.csv", JIRA, "Shop")
    data = yaml.safe_load(result.yaml_text)
    first = data["stories"][0]
    assert first["title"] == "SHOP-12: Apply a discount code"
    assert first["story"].startswith("As a shopper, I want to apply a code")
    assert [c["text"] for c in first["acceptance_criteria"]] == [
        "SAVE10 takes 10% off the subtotal.",
        "An unknown code is rejected with 404.",
    ]
    assert data["stories"][1]["title"].startswith("SHOP-14")  # the custom field counts
    assert result.skipped == ["SHOP-13 Refactor the cart service: no acceptance criteria found"]
    gherkin = import_stories("x.json", GITHUB, "Shop")
    assert yaml.safe_load(gherkin.yaml_text)["stories"][0]["acceptance_criteria"][0]["text"] == (
        "Given a cart with 2 mugs, When I check out, Then the stock drops by 2."
    )
    assert gherkin.skipped == ["#42 Docs typo: no acceptance criteria found"]


def test_bold_headings_and_numbered_lists_are_understood() -> None:
    body = "**Acceptance Criteria:**\n1. First rule\n2) Second rule\n\n**Out of scope**\n- not this"
    assert criteria_of(body) == ["First rule.", "Second rule."]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "empty"),
        ("a,b\n1,2\n", "Not a known export"),
        ("[{not json", "Not valid JSON"),
        ('{"title": "x"}', "JSON list"),
        (json.dumps([{"number": 1, "title": "x", "body": "no rules"}]), "none has acceptance"),
    ],
)
def test_unusable_files_are_explained(content: str, message: str) -> None:
    name = "f.json" if content.startswith(("[", "{")) else "f.csv"
    with pytest.raises(StoryImportError, match=message):
        import_stories(name, content, "A")


# -- in the app --------------------------------------------------------------------


@pytest.fixture
def idp() -> FakeIdP:
    return FakeIdP()


@pytest.fixture
async def state(tmp_path: Path, repo_root: Path, idp: FakeIdP) -> AsyncIterator[App]:
    async with sso_app(tmp_path, repo_root, idp) as app:
        yield app


async def test_an_import_fills_the_form_for_review(state: App, idp: FakeIdP) -> None:
    async with web_client(state) as client:
        await new_org(client, idp, "owner@acme.test", "Acme")
        page = await client.post(
            "/settings/projects/new/import",
            data={"name": "Shop", "base_url": "https://shop.acme.com"},
            files={"stories_import": ("jira.csv", JIRA.encode(), "text/csv")},
            headers=SAME,
        )
        assert page.status_code == 200
        assert "2 stories and 4 acceptance criteria imported from Jira" in page.text
        assert "SHOP-12: Apply a discount code" in page.text
        assert "1 issue(s) skipped" in page.text
        assert 'value="https://shop.acme.com"' in page.text  # the rest of the form is kept
        bad = await client.post(
            "/settings/projects/new/import",
            data={"name": "Shop"},
            files={"stories_import": ("x.csv", b"a,b\n", "text/csv")},
            headers=SAME,
        )
        assert bad.status_code == 400
        assert "Not a known export" in bad.text
