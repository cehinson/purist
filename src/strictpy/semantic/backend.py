"""The interface every type backend implements. Core."""

from pathlib import Path
from typing import Protocol

from strictpy.semantic.facts import TypeFacts


class TypeBackend(Protocol):
    """Type-checks a project and lowers the results into `TypeFacts`."""

    def analyze(
        self,
        files: tuple[Path, ...],
        root: Path,
        *,
        search_paths: tuple[Path, ...] = (),
        names: tuple[str, ...] = (),
    ) -> TypeFacts:
        """Facts for `files`; diagnostic paths are relative to `root`.

        `search_paths` are the project's source roots: imports of its own modules resolve
        there, as source, even when only some files are checked. Type errors are reported
        for `files` only. `names` are full names (`socket.htons`, `vendor.*`) to resolve to
        where they are defined (`TypeFacts.canonical_names`).
        """
        ...
