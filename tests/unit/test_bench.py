from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from proofline.bench.bugs import BugCatalog, BugType, SeededBug, check_bug, create_branches


@pytest.fixture
def catalog(repo_root: Path) -> BugCatalog:
    return BugCatalog.load(repo_root / "benchmark" / "bugs.yaml")


def test_catalog_is_valid_and_has_patches(catalog: BugCatalog, repo_root: Path) -> None:
    assert len(catalog.bugs) >= 8
    for bug in catalog.bugs:
        assert (repo_root / "benchmark" / "bugs" / bug.patch_name).is_file(), bug.id
        assert bug.branch == f"bug/{bug.id}-{bug.slug}"


def test_every_bug_targets_a_real_story_and_criterion(catalog: BugCatalog, repo_root: Path) -> None:
    import yaml

    stories = yaml.safe_load((repo_root / "benchmark/shoplite/stories.yaml").read_text())["stories"]
    criteria = {ac["id"] for s in stories for ac in s["acceptance_criteria"]}
    for bug in catalog.bugs:
        assert bug.criterion in criteria, bug.id
        assert bug.criterion.startswith(bug.story.replace("US", "AC")), bug.id


def test_ids_must_be_unique(catalog: BugCatalog) -> None:
    with pytest.raises(ValidationError, match="unique"):
        BugCatalog(app="x", bugs=[catalog.bugs[0], catalog.bugs[0]])


def test_get(catalog: BugCatalog) -> None:
    assert catalog.get("B01").type is BugType.API_LOGIC
    with pytest.raises(KeyError):
        catalog.get("B99")


def test_check_detects_a_seeded_bug(catalog: BugCatalog, repo_root: Path) -> None:
    bug = catalog.get("B07")
    result = check_bug(bug, repo_root / "benchmark/shoplite", repo_root / "benchmark/bugs")
    assert result.ok, result.output


def test_check_reports_a_patch_that_does_not_apply(
    catalog: BugCatalog, repo_root: Path, tmp_path: Path
) -> None:
    bug = catalog.get("B01")
    (tmp_path / bug.patch_name).write_text("not a patch\n")
    result = check_bug(bug, repo_root / "benchmark/shoplite", tmp_path)
    assert not result.applied
    assert not result.ok


def test_check_reports_an_undetected_bug(repo_root: Path, tmp_path: Path) -> None:
    harmless = SeededBug(
        id="B98", slug="harmless", title="Comment only", story="US-08", criterion="AC-08.1",
        type=BugType.DATA, files=["shoplite/money.py"], description="Not a bug.",
        oracle=["tests/test_cart.py::test_subtotal_counts_quantities"],
    )  # fmt: skip
    (tmp_path / harmless.patch_name).write_text(
        "--- a/benchmark/shoplite/shoplite/money.py\n"
        "+++ b/benchmark/shoplite/shoplite/money.py\n"
        "@@ -1,2 +1,3 @@\n"
        ' """Money helpers. Amounts are integer cents; percentages are whole numbers."""\n'
        "+# harmless\n"
        " \n"
    )
    result = check_bug(harmless, repo_root / "benchmark/shoplite", tmp_path)
    assert result.applied
    assert not result.detected


def test_create_branches_in_a_scratch_repo(
    catalog: BugCatalog, repo_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("GIT_AUTHOR", "GIT_COMMITTER"):
        monkeypatch.setenv(f"{var}_NAME", "t")
        monkeypatch.setenv(f"{var}_EMAIL", "t@example.com")
    repo = tmp_path / "repo"
    shutil.copytree(
        repo_root / "benchmark", repo / "benchmark", ignore=shutil.ignore_patterns("__pycache__")
    )
    git = ["git", "-C", str(repo)]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)

    create_branches(
        BugCatalog(app=catalog.app, bugs=[catalog.get("B07")]), repo, repo / "benchmark/bugs"
    )

    def out(*args: str) -> str:
        return subprocess.run([*git, *args], capture_output=True, text=True, check=True).stdout

    diff = out("diff", "main", "bug/B07-discount-truncates", "--", "benchmark/shoplite")
    assert "-    return (amount_cents * percent + 50) // 100" in diff
    assert out("status", "--porcelain") == ""
    assert out("worktree", "list").count("\n") == 1  # the temporary worktree is gone
