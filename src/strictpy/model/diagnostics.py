"""Diagnostics: what a rule reports. Core."""

from dataclasses import dataclass
from typing import final


@final
@dataclass(frozen=True, slots=True, order=True)
class Span:
    """A source range. Lines are 1-based, columns are 0-based (as in `ast`)."""

    path: str
    line: int
    col: int
    end_line: int
    end_col: int


@final
@dataclass(frozen=True, slots=True, order=True)
class Edit:
    """Replace `span` with `text`. Columns are UTF-8 byte offsets, as in `ast`.

    An empty span inserts. A span starting past the last line appends.
    """

    span: Span
    text: str


@final
@dataclass(frozen=True, slots=True)
class Autofix:
    """Edits that fix a diagnostic, and the names they need imported (`typing.Final`)."""

    edits: tuple[Edit, ...]
    imports: frozenset[str] = frozenset()


@final
@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One rule violation, with what is wrong, why it matters, and how to fix it."""

    rule_id: str
    span: Span
    what: str
    why: str
    fix: str
    autofix: Autofix | None = None
    """A safe, mechanical fix that `strictpy check --fix` applies."""


def sort_key(diagnostic: Diagnostic) -> tuple[Span, str]:
    """Order diagnostics by position, then rule ID."""
    return (diagnostic.span, diagnostic.rule_id)
