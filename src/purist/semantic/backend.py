"""The interface every type backend implements. Core."""

from pathlib import Path
from typing import Protocol

from purist.model.environment import PythonEnvironment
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

        `search_paths` are the project's source roots: imports of its own modules resolve
        there, as source, even when only some files are checked. Type errors are reported
        for `files` only. `names` are full names (`socket.htons`, `vendor.*`) to resolve to
        where they are defined (`TypeFacts.canonical_names`). `python` is the project's
        environment, where its third-party imports resolve, when it isn't the one the
        checker runs in. Raises `TypesStopped`
        when the checker stops before it has types.
        """
        ...
