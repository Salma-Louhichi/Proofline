"""Registered test targets.

Proofline only tests applications that are registered with an owner and a base
URL. Targets that are not explicitly marked ``test_env: true`` are treated as
read-only: the sandbox refuses every request except GET, HEAD and OPTIONS.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

from proofline.guardrails import PolicyViolation

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class UnknownTargetError(PolicyViolation):
    pass


class TrackerConfig(BaseModel):
    """Where approved bug reports and test pull requests go."""

    kind: Literal["local", "github", "jira", "linear"] = "local"
    repo: str | None = Field(default=None, pattern=r"^[\w.-]+/[\w.-]+$")  # github
    tests_path: str = "tests/proofline"
    labels: list[str] = Field(default_factory=lambda: ["proofline", "bug"])
    site: str | None = Field(default=None, pattern=r"^https://[\w.-]+(:\d+)?$")  # jira
    project_key: str | None = Field(default=None, pattern=r"^[A-Z][A-Z0-9_]{0,19}$")  # jira
    email: str | None = Field(default=None, max_length=254)  # jira: the token's owner
    team_id: str | None = Field(default=None, max_length=64)  # linear

    @model_validator(mode="after")
    def _complete(self) -> TrackerConfig:
        missing = {
            "github": ("repo",),
            "jira": ("site", "project_key", "email"),
            "linear": ("team_id",),
        }.get(self.kind, ())
        absent = [name for name in missing if not getattr(self, name)]
        if absent:
            raise ValueError(f"{self.kind} needs {', '.join(absent)}")
        return self


class Target(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Slug used on the command line, e.g. 'shoplite'.")
    owner: str = Field(min_length=1, description="Who is accountable for this environment.")
    base_url: HttpUrl
    test_env: bool = Field(
        default=False,
        description="True only for disposable environments where writes and deletes are safe.",
    )
    description: str = ""
    parallel_batches: int = Field(
        default=1,
        ge=1,
        le=8,
        description=(
            "Test batches (one per story folder) run at once. Keep 1 when tests share "
            "state through the app (for example a reset endpoint)."
        ),
    )
    tracker: TrackerConfig = Field(default_factory=TrackerConfig)
    stories: Path | None = Field(default=None, description="User stories (YAML) for this app.")
    openapi: Path | None = Field(default=None, description="OpenAPI document (JSON).")

    @field_validator("name")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not _NAME.match(value):
            raise ValueError("name must be a lowercase slug (a-z, 0-9, '-')")
        return value

    @property
    def host(self) -> str:
        assert self.base_url.host is not None  # HttpUrl always has a host
        return self.base_url.host

    @property
    def port(self) -> int:
        assert self.base_url.port is not None  # HttpUrl fills in the default port
        return self.base_url.port

    @property
    def allowlist(self) -> str:
        """Value for PROOFLINE_ALLOWED_HOSTS: this target's host and port only."""
        # pydantic already brackets IPv6 hosts ("[::1]"), which parse_allowlist expects.
        return f"{self.host}:{self.port}"

    @property
    def url(self) -> str:
        return str(self.base_url).rstrip("/")

    def check_method(self, method: str) -> None:
        if not self.test_env and method.upper() not in SAFE_METHODS:
            raise PolicyViolation(
                f"{method.upper()} refused: target '{self.name}' is not marked test_env: true"
            )


class TargetRegistry(BaseModel):
    targets: list[Target] = Field(default_factory=list)

    @field_validator("targets")
    @classmethod
    def _unique(cls, targets: list[Target]) -> list[Target]:
        names = [t.name for t in targets]
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise ValueError(f"duplicate target names: {', '.join(duplicates)}")
        return targets

    @classmethod
    def load(cls, path: Path) -> Self:
        """Relative stories/openapi paths are resolved against the targets file's folder."""
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        registry = cls.model_validate(data)
        base = path.resolve().parent
        registry.targets = [
            t.model_copy(
                update={
                    "stories": base / t.stories if t.stories else None,
                    "openapi": base / t.openapi if t.openapi else None,
                }
            )
            for t in registry.targets
        ]
        return registry

    def get(self, name: str) -> Target:
        for target in self.targets:
            if target.name == name:
                return target
        known = ", ".join(t.name for t in self.targets) or "none"
        raise UnknownTargetError(f"target '{name}' is not registered (registered: {known})")
