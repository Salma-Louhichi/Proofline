from __future__ import annotations

from pathlib import Path

import pytest

from proofline.guardrails.paths import (
    MAX_FILE_BYTES,
    WriteScopeError,
    resolve_in_scope,
    write_in_scope,
)


def test_writes_inside_scope(tmp_path: Path) -> None:
    path = write_in_scope(tmp_path, "api/test_cart.py", "def test_x(): pass\n")
    assert path == (tmp_path / "api" / "test_cart.py").resolve()
    assert path.read_text() == "def test_x(): pass\n"


@pytest.mark.parametrize(
    "relative",
    [
        "/etc/passwd.py",
        "../escape.py",
        "api/../../escape.py",
        "",
        "C:\\\\x.py",
        "api/.hidden.py",
        "a b.py",
    ],
)
def test_escaping_or_odd_paths_are_refused(tmp_path: Path, relative: str) -> None:
    with pytest.raises(WriteScopeError):
        resolve_in_scope(tmp_path, relative)


@pytest.mark.parametrize("name", ["conftest.py", "sub/conftest.py", "pytest.ini", "pyproject.toml"])
def test_pytest_configuration_files_are_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(WriteScopeError, match=r"configures pytest|file type"):
        resolve_in_scope(tmp_path, name)


@pytest.mark.parametrize("name", ["run.sh", "Makefile", "lib.so"])
def test_only_known_file_types(tmp_path: Path, name: str) -> None:
    with pytest.raises(WriteScopeError, match="file type"):
        resolve_in_scope(tmp_path, name)


def test_symlinked_folder_cannot_escape(tmp_path: Path) -> None:
    root, outside = tmp_path / "generated", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(WriteScopeError, match="outside"):
        write_in_scope(root, "link/test_x.py", "")
    assert not (outside / "test_x.py").exists()


def test_symlinked_file_is_refused(tmp_path: Path) -> None:
    (tmp_path / "real.py").write_text("")
    (tmp_path / "test_link.py").symlink_to(tmp_path / "real.py")
    with pytest.raises(WriteScopeError, match="symlink"):
        write_in_scope(tmp_path, "test_link.py", "x")


def test_size_limit(tmp_path: Path) -> None:
    with pytest.raises(WriteScopeError, match="larger"):
        write_in_scope(tmp_path, "test_big.py", "x" * (MAX_FILE_BYTES + 1))
