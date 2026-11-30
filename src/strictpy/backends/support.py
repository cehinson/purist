"""The mypy versions the backend is tested with. Core: imports nothing from mypy.

The backend uses mypy's internals (its build, nodes and lookup), which can change in any
release. The `types` extra in `pyproject.toml` asks only for the lowest tested mypy, so a
project that pins a newer mypy can still install strictpy: with an untested version, strictpy
warns and tries it, and falls back to the syntax tier if it fails. The development group
pins the whole tested range. A test keeps both equal to the values here.
"""

import re
from typing import Final

LOWEST_MYPY: Final = (2, 4, 1)
"""The oldest tested mypy, included."""
FIRST_UNTESTED_MYPY: Final = (2, 5)
"""The first mypy release not yet tested, excluded."""


def mypy_requirement() -> str:
    """The range as a version specifier: `>=2.4.1,<2.5`."""
    return f">={_dotted(LOWEST_MYPY)},<{_dotted(FIRST_UNTESTED_MYPY)}"


def mypy_minimum() -> str:
    """The `types` extra's requirement: `>=2.4.1`."""
    return f">={_dotted(LOWEST_MYPY)}"


def is_supported(version: str) -> bool:
    """Whether an installed mypy (`2.4.1`, `2.5.0+dev.1a2b`) is in the tested range."""
    release = _release(version)
    return release is not None and LOWEST_MYPY <= release < FIRST_UNTESTED_MYPY


def _release(version: str) -> tuple[int, ...] | None:
    """The leading numeric release of a version: `2.5.0rc1` gives `(2, 5, 0)`."""
    match = re.match(r"\d+(?:\.\d+)*", version)
    return None if match is None else tuple(int(part) for part in match.group().split("."))


def _dotted(release: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in release)
