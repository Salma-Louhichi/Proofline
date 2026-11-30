"""Seeded-bug catalogue for the benchmark.

Each bug is a patch against ShopLite (``benchmark/bugs/<id>.patch``) described in
``benchmark/bugs.yaml``. Patches are the source of truth; ``bug/<id>-<slug>``
branches are generated from them (see ADR-003). ``check`` proves every bug is
real: on a clean copy the oracle tests pass, and with the patch applied at least
one of them fails.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, Field, field_validator

# Patches are made from the repository root; this strips "a/benchmark/shoplite/".
_PATCH_STRIP = 3


class BugType(StrEnum):
    API_LOGIC = "api_logic"
    AUTH = "auth"
    UI = "ui"
    DATA = "data"
    ERROR_HANDLING = "error_handling"


class SeededBug(BaseModel):
    id: str = Field(pattern=r"^B\d{2}$")
    slug: str = Field(pattern=r"^[a-z0-9-]+$")
    title: str
    story: str = Field(pattern=r"^US-\d{2}$")
    criterion: str = Field(pattern=r"^AC-\d{2}\.\d$")
    type: BugType
    files: list[str]
    description: str
    oracle: list[str] = Field(min_length=1, description="ShopLite tests that must catch it.")

    @property
    def branch(self) -> str:
        return f"bug/{self.id}-{self.slug}"

    @property
    def patch_name(self) -> str:
        return f"{self.id}-{self.slug}.patch"


class BugCatalog(BaseModel):
    app: str
    bugs: list[SeededBug]

    @field_validator("bugs")
    @classmethod
    def _unique_ids(cls, bugs: list[SeededBug]) -> list[SeededBug]:
        ids = [b.id for b in bugs]
        if len(ids) != len(set(ids)):
            raise ValueError("bug ids must be unique")
        return bugs

    @classmethod
    def load(cls, path: Path) -> Self:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))

    def get(self, bug_id: str) -> SeededBug:
        for bug in self.bugs:
            if bug.id == bug_id:
                return bug
        raise KeyError(bug_id)


@dataclass(frozen=True)
class BugCheck:
    bug: SeededBug
    applied: bool
    detected: bool
    output: str

    @property
    def ok(self) -> bool:
        return self.applied and self.detected


def _copy_app(app_dir: Path, dest: Path) -> Path:
    target = dest / "app"
    shutil.copytree(app_dir, target, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    return target


def _pytest(cwd: Path, node_ids: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:randomly", *node_ids],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def apply_patch(patch: Path, app_copy: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "apply", f"-p{_PATCH_STRIP}", "--whitespace=nowarn", str(patch.resolve())],
        cwd=app_copy,
        capture_output=True,
        text=True,
        check=False,
    )


def check_clean(app_dir: Path, catalog: BugCatalog) -> subprocess.CompletedProcess[str]:
    """All oracle tests must pass on the unmodified app."""
    oracles = sorted({o for bug in catalog.bugs for o in bug.oracle})
    with tempfile.TemporaryDirectory(prefix="proofline-clean-") as tmp:
        return _pytest(_copy_app(app_dir, Path(tmp)), oracles)


def check_bug(bug: SeededBug, app_dir: Path, patches_dir: Path) -> BugCheck:
    with tempfile.TemporaryDirectory(prefix=f"proofline-{bug.id}-") as tmp:
        app_copy = _copy_app(app_dir, Path(tmp))
        applied = apply_patch(patches_dir / bug.patch_name, app_copy)
        if applied.returncode != 0:
            return BugCheck(bug, applied=False, detected=False, output=applied.stderr)
        result = _pytest(app_copy, bug.oracle)
        # pytest exit code 1 means "tests ran and some failed" — exactly what we want.
        return BugCheck(bug, True, result.returncode == 1, result.stdout[-3000:])


def create_branches(catalog: BugCatalog, repo: Path, patches_dir: Path, base: str = "main") -> None:
    """Create or refresh one ``bug/...`` branch per seeded bug, from ``base``."""
    for bug in catalog.bugs:
        with tempfile.TemporaryDirectory(prefix="proofline-branch-") as tmp:
            worktree = Path(tmp) / "wt"
            git = ["git", "-C", str(repo)]
            subprocess.run([*git, "worktree", "add", "-q", "-B", bug.branch, str(worktree), base],
                           check=True)  # fmt: skip
            try:
                wt = ["git", "-C", str(worktree)]
                subprocess.run(
                    [*wt, "apply", str((patches_dir / bug.patch_name).resolve())], check=True
                )
                subprocess.run([*wt, "add", "-A"], check=True)
                message = (
                    f"test(bench): seed {bug.id} {bug.title}\n\nStory {bug.story}, {bug.type}."
                )
                subprocess.run([*wt, "commit", "-q", "--no-verify", "-m", message], check=True)
            finally:
                subprocess.run([*git, "worktree", "remove", "--force", str(worktree)], check=True)
