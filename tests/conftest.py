"""Shared pytest fixtures."""

import os
import sys
from typing import Final

import pytest

from strictpy.io.allowlist_file import load_allowlist
from strictpy.semantic.allowlist import Allowlist

# mypy keeps its cache in one SQLite file. Parallel workers sharing it wait on each other's
# locks (a 0.2s test took over a minute under `-n auto`), so each worker gets its own.
# Subprocesses started by the CLI tests inherit it. The cache is per Python version too:
# `make versions` would otherwise invalidate one shared cache on every switch.
PYTHON: Final = "{}.{}".format(*sys.version_info[:2])
WORKER: Final = os.environ.get("PYTEST_XDIST_WORKER", "main")
os.environ.setdefault("MYPY_CACHE_DIR", f".mypy_cache/pytest-{PYTHON}-{WORKER}")


@pytest.fixture(scope="session")
def stdlib_allowlist() -> Allowlist:
    """The shipped allowlist of pure stdlib functions, read once per test run."""
    return load_allowlist(())
