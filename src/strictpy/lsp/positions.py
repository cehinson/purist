"""Positions as strictpy counts them, in the editor's units. Core.

strictpy's spans have 1-based lines and columns in UTF-8 bytes, as `ast` gives them. LSP
positions have 0-based lines and columns in the units the client and server agreed on:
UTF-16 code units unless the client offered UTF-8 or UTF-32.
"""

from dataclasses import dataclass
from typing import Final, Literal, final

from strictpy.model.diagnostics import Span

type Encoding = Literal["utf-8", "utf-16", "utf-32"]
ENCODINGS: Final[frozenset[Encoding]] = frozenset({"utf-8", "utf-16", "utf-32"})


@final
@dataclass(frozen=True, slots=True, order=True)
class Position:
    """A 0-based line and a column in the agreed units."""

    line: int
    character: int


@final
@dataclass(frozen=True, slots=True)
class Range:
    start: Position
    end: Position


def to_range(span: Span, lines: tuple[str, ...], encoding: Encoding) -> Range:
    """`span` in the editor's units. `lines` is the text the span was found in, as
    `str.splitlines()` gives it."""
    start = to_position(span.line, span.col, lines, encoding)
    return Range(start, max(start, to_position(span.end_line, span.end_col, lines, encoding)))


def to_position(line: int, byte_col: int, lines: tuple[str, ...], encoding: Encoding) -> Position:
    """A 1-based line and a UTF-8 byte column in the editor's units. A line past the end
    is the end of the text, as strictpy's edits mean it."""
    if line > len(lines):
        return Position(len(lines), 0)
    text = lines[line - 1]
    before = text.encode("utf-8")[:byte_col].decode("utf-8", errors="ignore")
    return Position(line - 1, units(before, encoding))


def units(text: str, encoding: Encoding) -> int:
    """How long `text` is in the given units."""
    match encoding:
        case "utf-8":
            return len(text.encode("utf-8"))
        case "utf-16":
            return len(text.encode("utf-16-le")) // 2
        case "utf-32":
            return len(text)
