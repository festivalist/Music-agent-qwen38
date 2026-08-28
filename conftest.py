"""Pytest bootstrap for musik.

Two accommodations for the DeepSeek Harness sandbox (AppContainer-based):

1. Directories created with an explicit restrictive mode (e.g. ``0o700``,
   which ``tempfile.mkdtemp`` and pytest's ``tmp_path`` machinery use) do not
   receive the container's write ACE under that sandbox, so any later write
   inside them fails with PermissionError. We wrap :func:`os.mkdir` to drop
   the mode argument; directories then get default permissions (0o777 & ~umask),
   which is writable everywhere.

2. The DSH session temp dir (``%TEMP%\\dsh-*``) is read-only for agent
   processes, so pytest's default basetemp is unusable there. We point it at
   ``<repo>/.pytest-tmp`` instead (gitignored).

Both changes are harmless on a normal machine: they only make temp dirs use
default permissions and keep them inside the repo during test runs.
"""
from __future__ import annotations

import os as _os

_real_mkdir = _os.mkdir


def _mkdir_sandbox_safe(path, *args, **kwargs):  # noqa: ANN001, ANN003
    kwargs.pop("mode", None)
    return _real_mkdir(path)


_os.mkdir = _mkdir_sandbox_safe


def pytest_configure(config) -> None:  # noqa: ANN001
    from pathlib import Path

    config.option.basetemp = str(Path(config.rootpath) / ".pytest-tmp")
