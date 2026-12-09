"""The interface every type backend implements. Core."""

from pathlib import Path
from typing import Protocol

from purist.model import PythonEnvironment
from purist.semantic.facts import TypeFacts


class TypesStopped(Exception):  # noqa: N818 (a stop, not a bug)
    """The type checker stopped before it had types for any file: a blocking error, such
    as a syntax error mypy can't skip. The message says why, for the user."""


class TypeBackend(Protocol):
    """Type-checks a project and lowers the results into `TypeFacts`."""

    def analyze(
        self,
        files: tuple[Path, ...],
        root: Path,
        *,
        search_paths: tuple[Path, ...] = (),
        names: tuple[str, ...] = (),
        python: PythonEnvironment | None = None,
    ) -> TypeFacts:
        """Facts for `files`; diagnostic paths are relative to `root`.

        Imports of the project's own modules resolve in `search_paths`, its source roots,
        and third-party ones in `python` when given. `names` (`socket.htons`, `vendor.*`)
        are resolved to where they're defined. Raises `TypesStopped` without types.
        """
        ...
