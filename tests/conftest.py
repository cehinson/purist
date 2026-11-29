"""Shared pytest fixtures."""

import os

import pytest

from strictpy.io.allowlist_file import load_allowlist
from strictpy.semantic.allowlist import Allowlist

# mypy keeps its cache in one SQLite file. Parallel workers sharing it wait on each other's
# locks (a 0.2s test took over a minute under `-n auto`), so each worker gets its own.
# Subprocesses started by the CLI tests inherit it.
os.environ.setdefault(
    "MYPY_CACHE_DIR", f".mypy_cache/pytest-{os.environ.get('PYTEST_XDIST_WORKER', 'main')}"
)


@pytest.fixture(scope="session")
def stdlib_allowlist() -> Allowlist:
    """The shipped allowlist of pure stdlib functions, read once per test run."""
    return load_allowlist(())
