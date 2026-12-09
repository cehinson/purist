"""The Python environment a project is checked against. Core."""

from dataclasses import dataclass
from pathlib import Path
from typing import final


@final
@dataclass(frozen=True, slots=True)
class PythonEnvironment:
    """The interpreter the project runs on, which need not be the one purist runs on
    (purist installed as a tool, say): its libraries are what the project's imports
    resolve to."""

    executable: Path
    version: tuple[int, int]
    search_path: tuple[Path, ...]
    """The interpreter's `sys.path`: where its imports are found."""


@final
@dataclass(frozen=True, slots=True)
class PythonNotFound:
    """The environment asked for, or found, has no Python purist can run. The message
    says which and how to fix it, for the user."""

    message: str
