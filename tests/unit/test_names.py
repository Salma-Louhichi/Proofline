"""Names a test uses but never defines."""

from __future__ import annotations

from pathlib import Path

import pytest

from proofline.runner.names import undefined_names


def test_a_helper_using_a_fixture_it_was_not_given_is_found() -> None:
    source = """
import httpx

def add_to_cart(sku):
    return auth_api.post("/api/cart/items", json={"sku": sku})

def test_tc001(auth_api: httpx.Client):
    assert add_to_cart("A").status_code == 201
"""
    assert undefined_names(source) == [("auth_api", 5)]


@pytest.mark.parametrize(
    "source",
    [
        "from __future__ import annotations\nimport os.path as p\nX = [i for i in range(3)]\n"
        "def f(a, *b, **c):\n    with open(a) as fh:\n        return lambda z: (z, fh, p, X, b, c)\n",
        "def f():\n    global counter\n    counter = 1\ndef g():\n    return counter, __file__\n",
        "class A:\n    y = 1\n    def m(self):\n        return super().__init__(), __class__, later()\n"
        "def later():\n    try:\n        pass\n    except ValueError as exc:\n        return exc\n",
        "def f(x):\n    match x:\n        case {'a': v}:\n            return v\n"
        "    return [w for y in x if (w := y)]\n",
        "from helpers import *\nprint(anything)\n",
        "def broken(:\n",
    ],
)
def test_valid_code_is_left_alone(source: str) -> None:
    assert undefined_names(source) == []


def test_no_false_alarm_on_real_code(repo_root: Path) -> None:
    for path in [*repo_root.glob("src/**/*.py"), *repo_root.glob("tests/**/*.py")]:
        assert undefined_names(path.read_text(encoding="utf-8")) == [], path
