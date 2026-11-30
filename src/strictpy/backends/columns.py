"""Where mypy puts expressions on lines with non-ASCII characters. Core.

Rules look types up by the span `ast` gives an expression, where columns are UTF-8 byte
offsets. On ASCII lines mypy's spans are the same. On other lines mypy's parser gives
columns that are neither bytes nor characters. Measured with mypy 2.4:

- a start column is `2 * (character column) - (byte column)`;
- end columns mostly follow the same formula, but not after some string literals.

So expressions are paired by where they start, not by their whole span: mypy's and `ast`'s
expressions on the same line that start at the same (converted) column are paired in order
of where they end, if both sides have the same number of them and of the same kinds. Any
group that doesn't line up is left out, so a type can be dropped, never put on the wrong
expression.
"""

import ast
import re
from collections.abc import Iterable, Sequence
from types import MappingProxyType
from typing import Final

from strictpy.semantic.facts import SpanKey

LINE_BREAK: Final = re.compile(r"\r\n|\r|\n")
NO_SPANS: Final[MappingProxyType[SpanKey, SpanKey]] = MappingProxyType({})

type Start = tuple[int, int, int]
"""Start line, converted start column, end line."""

# mypy's expression classes, by the `ast` class they come from.
MYPY_KINDS: Final = MappingProxyType(
    {
        "NameExpr": "Name",
        "MemberExpr": "Attribute",
        "CallExpr": "Call",
        "IndexExpr": "Subscript",
        "SliceExpr": "Slice",
        "OpExpr": "BinOp",
        "ComparisonExpr": "Compare",
        "UnaryExpr": "UnaryOp",
        "StrExpr": "Constant",
        "BytesExpr": "Constant",
        "IntExpr": "Constant",
        "FloatExpr": "Constant",
        "ComplexExpr": "Constant",
        "EllipsisExpr": "Constant",
        "ListExpr": "List",
        "TupleExpr": "Tuple",
        "SetExpr": "Set",
        "DictExpr": "Dict",
        "ConditionalExpr": "IfExp",
        "LambdaExpr": "Lambda",
        "ListComprehension": "ListComp",
        "SetComprehension": "SetComp",
        "DictionaryComprehension": "DictComp",
        "GeneratorExpr": "GeneratorExp",
        "AssignmentExpr": "NamedExpr",
        "AwaitExpr": "Await",
        "YieldExpr": "Yield",
        "YieldFromExpr": "YieldFrom",
        "StarExpr": "Starred",
    }
)


def source_lines(text: str) -> tuple[str, ...]:
    """The lines of a source file, split where Python splits them (`str.splitlines` also
    splits at form feeds and other characters that Python treats as part of a line)."""
    return tuple(LINE_BREAK.split(text))


def mypy_spans(
    text: str, mypy: Iterable[tuple[SpanKey, str]]
) -> MappingProxyType[SpanKey, SpanKey]:
    """For mypy's expressions (span and class name) that start or end on a line that isn't
    plain ASCII, the span `ast` gives the same expression. Empty for an all-ASCII file."""
    if text.isascii():
        return NO_SPANS
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):  # mypy read it, so this is unlikely; drop the types
        return NO_SPANS
    lines = source_lines(text)
    theirs: dict[Start, list[tuple[int, str, SpanKey]]] = {}
    for span, name in mypy:
        if not _plain(lines, span):
            theirs.setdefault(span[:3], []).append((span[3], MYPY_KINDS.get(name, name), span))
    ours: dict[Start, list[tuple[int, str, SpanKey]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr) or node.end_lineno is None or node.end_col_offset is None:
            continue
        span = (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset)
        if not _plain(lines, span):
            column = _mypy_column(_line(lines, node.lineno), node.col_offset)
            ours.setdefault((node.lineno, column, node.end_lineno), []).append(
                (span[3], _kind(node), span)
            )
    paired: dict[SpanKey, SpanKey] = {}
    for start, group in theirs.items():
        paired.update(_pair(group, ours.get(start, [])))
    return MappingProxyType(paired)


def _pair(
    theirs: Sequence[tuple[int, str, SpanKey]], ours: Sequence[tuple[int, str, SpanKey]]
) -> tuple[tuple[SpanKey, SpanKey], ...]:
    """Pair expressions that start at the same place, innermost first, if they line up."""
    if len(theirs) != len(ours) or len({end for end, _, _ in theirs}) != len(theirs):
        return ()
    pairs = tuple(zip(sorted(theirs), sorted(ours), strict=True))
    if any(t_kind != o_kind for (_, t_kind, _), (_, o_kind, _) in pairs):
        return ()
    return tuple((t_span, o_span) for (_, _, t_span), (_, _, o_span) in pairs)


def _kind(node: ast.expr) -> str:
    match node:
        case ast.Constant(value=None | True | False):
            return "Name"  # mypy reads `None`, `True` and `False` as names
        case ast.BoolOp():
            return "BinOp"  # mypy has one class for `a + b` and `a and b`
        case _:
            return type(node).__name__


def _plain(lines: Sequence[str], span: SpanKey) -> bool:
    return _line(lines, span[0]).isascii() and _line(lines, span[2]).isascii()


def _line(lines: Sequence[str], number: int) -> str:
    return lines[number - 1] if 0 < number <= len(lines) else ""


def _mypy_column(line: str, byte_column: int) -> int:
    characters = len(line.encode()[:byte_column].decode(errors="ignore"))
    return 2 * characters - byte_column
