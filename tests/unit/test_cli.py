from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from proofline import __version__
from proofline.cli import app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_targets_list(repo_root: Path) -> None:
    result = runner.invoke(
        app, ["targets", "list", "--targets-file", str(repo_root / "targets.yaml")]
    )
    assert result.exit_code == 0
    assert "shoplite" in result.output


def test_bench_bugs(repo_root: Path) -> None:
    result = runner.invoke(app, ["bench", "bugs", "--bench-dir", str(repo_root / "benchmark")])
    assert result.exit_code == 0
    assert "B08" in result.output


def test_sandbox_run_refuses_unregistered_target(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROOFLINE_TARGETS_FILE", str(repo_root / "targets.yaml"))
    result = runner.invoke(app, ["sandbox", "run", str(tmp_path), "--target", "production"])
    assert result.exit_code == 2
    assert "not registered" in result.output


def test_sandbox_run_with_fake_docker(
    tmp_path: Path, repo_root: Path, fake_docker: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PROOFLINE_TARGETS_FILE", str(repo_root / "targets.yaml"))
    monkeypatch.setenv("PROOFLINE_DOCKER_BINARY", fake_docker)
    monkeypatch.setenv("PROOFLINE_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FAKE_DOCKER_MODE", "ok")
    tests = tmp_path / "suite"
    tests.mkdir()
    result = runner.invoke(app, ["sandbox", "run", str(tests), "--target", "shoplite"])
    assert result.exit_code == 1  # one failing test in the fake report
    assert "1 passed, 1 failed" in result.output
    assert list((tmp_path / "runs").glob("*/result.json"))

    as_json = runner.invoke(app, ["sandbox", "run", str(tests), "-t", "shoplite", "--json"])
    assert '"failed": 1' in as_json.output


def test_bench_check_one_bug(repo_root: Path) -> None:
    result = runner.invoke(
        app, ["bench", "check", "--bench-dir", str(repo_root / "benchmark"), "--only", "B07"]
    )
    assert result.exit_code == 0, result.output
    assert "B07" in result.output
    assert "B01" not in result.output


def test_bench_check_reports_failures(tmp_path: Path, repo_root: Path) -> None:
    bench = tmp_path / "benchmark"
    shutil.copytree(repo_root / "benchmark", bench, ignore=shutil.ignore_patterns("__pycache__"))
    (bench / "bugs" / "B07-discount-truncates.patch").write_text("garbage\n")
    result = runner.invoke(app, ["bench", "check", "--bench-dir", str(bench), "--only", "B07"])
    assert result.exit_code == 1
    assert "patch does not apply" in result.output
