from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import Target, TargetRegistry, UnknownTargetError


def make(**overrides: object) -> Target:
    data: dict[str, object] = {
        "name": "shoplite",
        "owner": "me",
        "base_url": "http://shoplite:8000",
    }
    data.update(overrides)
    return Target.model_validate(data)


def test_allowlist_is_host_and_port_only() -> None:
    assert make().allowlist == "shoplite:8000"
    assert make(base_url="https://api.example.com/v1").allowlist == "api.example.com:443"
    assert make(base_url="http://[::1]:9000").allowlist == "[::1]:9000"


def test_url_has_no_trailing_slash() -> None:
    assert make(base_url="http://shoplite:8000/").url == "http://shoplite:8000"


def test_targets_are_read_only_unless_marked_test_env() -> None:
    prod = make()
    prod.check_method("get")
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(PolicyViolation, match="not marked test_env"):
            prod.check_method(method)
    make(test_env=True).check_method("DELETE")


@pytest.mark.parametrize("name", ["ShopLite", "-x", "a b", ""])
def test_name_must_be_a_slug(name: str) -> None:
    with pytest.raises(ValidationError):
        make(name=name)


def test_owner_is_required() -> None:
    with pytest.raises(ValidationError):
        make(owner="")


def test_registry_load_and_lookup(tmp_path: Path) -> None:
    path = tmp_path / "targets.yaml"
    path.write_text(
        "targets:\n  - {name: a, owner: me, base_url: 'http://a:1'}\n"
        "  - {name: b, owner: me, base_url: 'http://b:2', test_env: true}\n"
    )
    registry = TargetRegistry.load(path)
    assert registry.get("b").test_env
    with pytest.raises(UnknownTargetError, match="registered: a, b"):
        registry.get("prod")


def test_registry_rejects_duplicates() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        TargetRegistry(targets=[make(), make()])


def test_empty_registry_file(tmp_path: Path) -> None:
    path = tmp_path / "targets.yaml"
    path.write_text("")
    with pytest.raises(UnknownTargetError, match="registered: none"):
        TargetRegistry.load(path).get("x")


def test_repository_targets_file_is_valid(repo_root: Path) -> None:
    assert TargetRegistry.load(repo_root / "targets.yaml").get("shoplite").test_env
