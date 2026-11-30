from __future__ import annotations

from pathlib import Path

import pytest

from proofline.specs import StorySet, condense_openapi, load_openapi


@pytest.fixture
def condensed(repo_root: Path) -> str:
    return condense_openapi(load_openapi(repo_root / "benchmark/shoplite/openapi.json"))


def test_every_operation_is_listed(condensed: str, repo_root: Path) -> None:
    spec = load_openapi(repo_root / "benchmark/shoplite/openapi.json")
    for path, item in spec["paths"].items():
        for method in item:
            assert f"{method.upper()} {path}" in condensed


def test_constraints_bodies_auth_and_codes_survive(condensed: str) -> None:
    add_item = condensed.split("POST /api/cart/items")[1].split("\n\n")[0]
    assert "[auth: bearer]" in add_item
    assert "quantity: integer(minimum=1, maximum=10)" in add_item
    assert "409:" in add_item
    assert "query page_size?: integer(minimum=1, maximum=50, default=10)" in condensed
    assert "price_cents: integer" in condensed


def test_condensed_is_much_smaller(condensed: str, repo_root: Path) -> None:
    raw = (repo_root / "benchmark/shoplite/openapi.json").read_text()
    assert len(condensed) < len(raw) / 2


def test_stories(repo_root: Path) -> None:
    stories = StorySet.load(repo_root / "benchmark/shoplite/stories.yaml")
    assert len(stories.stories) == 12
    assert len(stories.criteria) == 37
    assert stories.story_of("AC-08.3").id == "US-08"
    with pytest.raises(KeyError):
        stories.story_of("AC-99.9")
    text = stories.as_text()
    assert "alice@shoplite.test" in text
    assert "AC-12.3:" in text
