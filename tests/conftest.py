"""Shared pytest fixtures."""

import os
import sys
from typing import Final

import pytest

from purist.io import load_allowlist
from purist.semantic import Allowlist

# mypy keeps its cache in one SQLite file. Parallel workers sharing it wait on each other's
# locks (a 0.2s test took over a minute under `-n auto`), so each worker gets its own:
# set, not `setdefault`, since workers start with the main process's environment.
# Subprocesses started by the CLI tests inherit it. The cache is per Python version too:
# `make versions` would otherwise invalidate one shared cache on every switch.
PYTHON: Final = "{}.{}".format(*sys.version_info[:2])
WORKER: Final = os.environ.get("PYTEST_XDIST_WORKER", "main")
os.environ["MYPY_CACHE_DIR"] = f".mypy_cache/pytest-{PYTHON}-{WORKER}"


@pytest.fixture(scope="session")
def stdlib_allowlist() -> Allowlist:
    """The shipped allowlist of pure stdlib functions, read once per test run."""
    return load_allowlist(())
