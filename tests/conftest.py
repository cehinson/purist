"""Shared pytest fixtures."""

import pytest

from strictpy.io.allowlist_file import load_allowlist
from strictpy.semantic.allowlist import Allowlist


@pytest.fixture(scope="session")
def stdlib_allowlist() -> Allowlist:
    """The shipped allowlist of pure stdlib functions, read once per test run."""
    return load_allowlist(())
