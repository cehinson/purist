"""The interface every type backend implements. Core."""

from pathlib import Path
from typing import Protocol

from strictpy.semantic.facts import TypeFacts


class TypeBackend(Protocol):
    """Type-checks a project and lowers the results into `TypeFacts`."""

    def analyze(self, files: tuple[Path, ...], root: Path) -> TypeFacts:
        """Facts for `files`; diagnostic paths are relative to `root`."""
        ...
