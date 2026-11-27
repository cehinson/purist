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
@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One rule violation, with what is wrong, why it matters, and how to fix it."""

    rule_id: str
    span: Span
    what: str
    why: str
    fix: str


def sort_key(diagnostic: Diagnostic) -> tuple[Span, str]:
    """Order diagnostics by position, then rule ID."""
    return (diagnostic.span, diagnostic.rule_id)
