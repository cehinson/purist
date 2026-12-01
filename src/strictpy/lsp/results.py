"""Which findings the editor shows for each file. Core.

The type tier runs on save, over the files on disk. While a file has unsaved changes, the
syntax rules run on its text as typed. What only the type tier found is kept from the
last save until the next one. Its positions may be a little off in the meantime.
"""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from strictpy.model.diagnostics import Diagnostic


@final
@dataclass(frozen=True, slots=True)
class FileFindings:
    """What to show for one file, and the text the findings were made on. A finding
    found on other text than the editor's is shown but has no fix."""

    text: str
    diagnostics: tuple[Diagnostic, ...]
    stale: tuple[Diagnostic, ...] = ()
    """From the last save, while the file has unsaved changes: shown, never fixed."""

    @property
    def shown(self) -> tuple[Diagnostic, ...]:
        return (*self.diagnostics, *self.stale)


type Findings = MappingProxyType[str, FileFindings]


def by_path(diagnostics: Iterable[Diagnostic], texts: Mapping[str, str]) -> dict[str, FileFindings]:
    """The diagnostics of each file in `texts`, paired with its text. Files with nothing
    to report are included, so the editor clears what it showed for them."""
    grouped: dict[str, list[Diagnostic]] = {path: [] for path in texts}
    for diagnostic in diagnostics:
        grouped.setdefault(diagnostic.span.path, []).append(diagnostic)
    return {
        path: FileFindings(texts.get(path, ""), tuple(found)) for path, found in grouped.items()
    }


def typed_only(
    typed: tuple[Diagnostic, ...], syntax: tuple[Diagnostic, ...]
) -> tuple[Diagnostic, ...]:
    """What a check with types found that one without types, on the same text, didn't."""
    unmatched = Counter(syntax)
    found: list[Diagnostic] = []
    for diagnostic in typed:
        if unmatched[diagnostic]:
            unmatched[diagnostic] -= 1
        else:
            found.append(diagnostic)
    return tuple(found)


def while_editing(
    saved: FileFindings, typed_extra: tuple[Diagnostic, ...], edited: FileFindings
) -> FileFindings:
    """A file with unsaved changes: the syntax findings on its text as typed, and what
    only the type tier found at the last save. `saved` is that save's findings."""
    if edited.text == saved.text:
        return saved
    return FileFindings(edited.text, edited.diagnostics, typed_extra)


def changed(old: Findings, new: Findings) -> tuple[str, ...]:
    """Files whose shown findings differ: published again, or cleared."""
    paths = sorted(old.keys() | new.keys())
    return tuple(
        path
        for path in paths
        if (old[path].shown if path in old else ()) != (new[path].shown if path in new else ())
    )
