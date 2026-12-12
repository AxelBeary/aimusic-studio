"""Local test fixtures.

This host runs under a Windows file sandbox whose inherited ACEs leave a
directory created with mode 0o700 unenumerable -- even for the process that
just created it. pytest's stock tmp_path(tmp_path_factory) creates exactly
such directories (pytest/tmpdir.py hardcodes 0o700), so every test that
touches tmp_path fails here with "PermissionError: [WinError 5]".

The shim is deliberately narrow:

* it probes the real capability at import time and does nothing when the host
  behaves normally, so this file is harmless on Linux/CI;
* the fallback directory lives under the pytest basetemp when one is
  configured, and only otherwise under ./.tmp (git-ignored);
* it never changes how tests are collected or which assertions run.

Delete this file if the host ever creates 0o700 directories successfully.
"""
import itertools
import os
import pathlib
from uuid import uuid4

import pytest

_counter = itertools.count(1)
_run_id = uuid4().hex


def _creates_enumerable_0700() -> bool:
    """True when a 0o700 directory can be listed, i.e. the shim is unneeded."""
    probe = pathlib.Path(__file__).parent / ".perm-probe"
    try:
        probe.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        return True  # cannot even probe: let pytest handle it normally
    try:
        list(os.scandir(probe))
        return True
    except OSError:
        return False
    finally:
        try:
            probe.rmdir()
        except OSError:
            pass


NEEDS_SHIM = not _creates_enumerable_0700()


def _base():
    root = os.environ.get("PYTEST_BASETEMP") or os.path.join(
        os.getcwd(), ".tmp", "pytest-cases")
    # The counter restarts with each pytest process. Never reuse a prior library.
    directory = pathlib.Path(root) / _run_id
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    return directory


def _new_dir(name):
    directory = _base() / f"{name}{next(_counter)}"
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    return directory


class _Factory:
    def mktemp(self, name, numbered=True):
        return _new_dir(name)

    def getbasetemp(self):
        return _base()


if NEEDS_SHIM:
    @pytest.fixture
    def tmp_path():
        return _new_dir("c")

    @pytest.fixture(scope="session")
    def tmp_path_factory():
        return _Factory()
