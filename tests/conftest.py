"""Shared pytest isolation fixtures and write-guardrails for Moonlight tests."""

from __future__ import annotations

import builtins
import io
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from moonlight.config import (
    DEFAULT_OBSIDIAN_VAULT_ROOT,
    DEFAULT_RESEARCH_CLI_ROOT,
    DEFAULT_RSI_CLI_ROOT,
    MoonlightPaths,
)
from moonlight.storage.db import Storage

_PROTECTED_ROOTS: tuple[Path, ...] = (
    Path("~/.moonlight").expanduser().resolve(),
    Path("~/.local/bin").expanduser().resolve(),
    DEFAULT_RESEARCH_CLI_ROOT.resolve(),
    DEFAULT_RSI_CLI_ROOT.resolve(),
    DEFAULT_OBSIDIAN_VAULT_ROOT.resolve(),
)


def _is_protected_write_target(target: Any, allowed_root: Path) -> bool:
    if not isinstance(target, (str, os.PathLike)):
        return False
    try:
        resolved = Path(target).expanduser().resolve()
    except OSError:
        return False
    if resolved == allowed_root or resolved.is_relative_to(allowed_root):
        return False
    return any(resolved == root or resolved.is_relative_to(root) for root in _PROTECTED_ROOTS)


def _assert_not_protected(target: Any, allowed_root: Path, op: str) -> None:
    if _is_protected_write_target(target, allowed_root):
        raise PermissionError(
            f"Test isolation blocked {op} on protected path: {target}. "
            "Use tmp_path and monkeypatch RESEARCH_CLI_ROOT / OBSIDIAN_VAULT_ROOT."
        )


@pytest.fixture(autouse=True)
def isolated_moonlight_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect MOONLIGHT_HOME to a fresh tmp_path per test and block writes to real user trees."""
    home = (tmp_path / "moonlight_home").resolve()
    monkeypatch.setenv("MOONLIGHT_HOME", str(home))
    # Ensure CLI tests never spawn external daemons or touch ~/.moonlight
    monkeypatch.setenv("MOONLIGHT_CLI_INPROCESS", "1")

    allowed_root = tmp_path.resolve()

    orig_open = builtins.open
    orig_io_open = io.open
    orig_path_open = Path.open
    orig_os_open = os.open
    orig_os_makedirs = os.makedirs
    orig_path_mkdir = Path.mkdir
    orig_path_unlink = Path.unlink
    orig_path_rmdir = Path.rmdir
    orig_path_rename = Path.rename
    orig_path_replace = Path.replace

    def guarded_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(ch in mode for ch in ("w", "a", "x", "+")):
            _assert_not_protected(file, allowed_root, f"open({mode!r})")
        return orig_open(file, mode, *args, **kwargs)

    def guarded_io_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(ch in mode for ch in ("w", "a", "x", "+")):
            _assert_not_protected(file, allowed_root, f"io.open({mode!r})")
        return orig_io_open(file, mode, *args, **kwargs)

    def guarded_path_open(
        self: Path, mode: str = "r", *args: Any, **kwargs: Any
    ) -> Any:
        if any(ch in mode for ch in ("w", "a", "x", "+")):
            _assert_not_protected(self, allowed_root, f"Path.open({mode!r})")
        return orig_path_open(self, mode, *args, **kwargs)

    def guarded_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        write_mask = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if flags & write_mask:
            _assert_not_protected(path, allowed_root, "os.open(write)")
        return orig_os_open(path, flags, *args, **kwargs)

    def guarded_os_makedirs(name: Any, mode: int = 0o777, exist_ok: bool = False) -> None:
        _assert_not_protected(name, allowed_root, "os.makedirs")
        orig_os_makedirs(name, mode, exist_ok)

    def guarded_path_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        _assert_not_protected(self, allowed_root, "Path.mkdir")
        orig_path_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

    def guarded_path_unlink(self: Path, missing_ok: bool = False) -> None:
        _assert_not_protected(self, allowed_root, "Path.unlink")
        orig_path_unlink(self, missing_ok=missing_ok)

    def guarded_path_rmdir(self: Path) -> None:
        _assert_not_protected(self, allowed_root, "Path.rmdir")
        orig_path_rmdir(self)

    def guarded_path_rename(self: Path, target: Any) -> Path:
        _assert_not_protected(self, allowed_root, "Path.rename(src)")
        _assert_not_protected(target, allowed_root, "Path.rename(dst)")
        return orig_path_rename(self, target)

    def guarded_path_replace(self: Path, target: Any) -> Path:
        _assert_not_protected(self, allowed_root, "Path.replace(src)")
        _assert_not_protected(target, allowed_root, "Path.replace(dst)")
        return orig_path_replace(self, target)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_io_open)
    monkeypatch.setattr(Path, "open", guarded_path_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    monkeypatch.setattr(os, "makedirs", guarded_os_makedirs)
    monkeypatch.setattr(Path, "mkdir", guarded_path_mkdir)
    monkeypatch.setattr(Path, "unlink", guarded_path_unlink)
    monkeypatch.setattr(Path, "rmdir", guarded_path_rmdir)
    monkeypatch.setattr(Path, "rename", guarded_path_rename)
    monkeypatch.setattr(Path, "replace", guarded_path_replace)

    return home


@pytest.fixture
def moonlight_paths(isolated_moonlight_home: Path) -> MoonlightPaths:
    return MoonlightPaths.from_env(isolated_moonlight_home)


@pytest.fixture
def storage(moonlight_paths: MoonlightPaths) -> Iterator[Storage]:
    moonlight_paths.home.mkdir(parents=True, exist_ok=True)
    db = Storage(moonlight_paths.db_path)
    try:
        yield db
    finally:
        db.close()
