"""The RES001 autofix: `open(p).read()` to `Path(p).read_text()`. Core.

`Path.read_text()` opens the file with the same arguments and reads it the same way, then
closes it at once instead of leaving that to the garbage collector. The fix is offered
only where nothing else can differ:

- `Path` changes some strings: `Path("")` is `.`, and `Path("a/")` is `a`, so `open` and
  `read_text` would read different files. A string must be a literal that `Path` keeps as
  written; a string variable could be anything.
- An object typed `Path` may be a subclass with its own `read_text`, so it is wrapped in
  `Path(...)` too, which gives a plain `Path` with the same text.
- Only the arguments `read_text` takes the same way: a reading mode, `encoding` and
  `errors`. `newline`, `buffering` and `opener` have no equivalent.
- The text the fix deletes is on one line, so no comment inside the call is lost.
"""

import ast
from pathlib import PurePosixPath
from typing import Final

from strictpy.model.diagnostics import Autofix, Edit, Span
from strictpy.semantic.facts import NamedT
from strictpy.semantic.view import SemanticView
from strictpy.syntax.autofixes import importable_name
from strictpy.syntax.context import FileContext

TEXT_MODES: Final = frozenset({"r", "rt", "tr"})
BINARY_MODES: Final = frozenset({"rb", "br"})
TEXT_KEYWORDS: Final = frozenset({"encoding", "errors"})
PATH_CLASSES: Final = frozenset({"pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath"})


def read_fix(call: ast.Call, ctx: FileContext, view: SemanticView) -> Autofix | None:
    """The fix for `call`, an `open(...)` whose result is read and dropped; None unless
    the rewrite reads the same file the same way."""
    read = ctx.parent(call)
    outer = None if read is None else ctx.parent(read)
    match call.args, outer:
        case [path], ast.Call(func=ast.Attribute(attr="read"), args=[], keywords=[]):
            mode_arg = None
        case [path, mode_arg], ast.Call(func=ast.Attribute(attr="read"), args=[], keywords=[]):
            pass
        case _:
            return None
    if ctx.qualified_name(call.func) != "builtins.open":
        return None
    method = _method(call, mode_arg)
    named = importable_name("Path", ("pathlib",), ctx)
    if method is None or named is None or not _keeps_meaning(path, view):
        return None
    written, imports = named
    stretches = _deleted(ctx, call, path, outer)
    if stretches is None:
        return None
    # `open(` becomes `Path(`; what follows the path becomes `).read_text(`, and after
    # any kept keywords, the closing `)`.
    keeps = any(keyword.arg != "mode" for keyword in call.keywords)
    texts = (f"{written}(", f").{method}(", ")") if keeps else (f"{written}(", f").{method}()")
    return Autofix(tuple(map(Edit, stretches, texts)), imports)


def _method(call: ast.Call, mode_arg: ast.expr | None) -> str | None:
    """`read_text` or `read_bytes`, for the mode `call` opens with; None if it is not a
    plain reading mode, or other arguments are given."""
    modes = [keyword.value for keyword in call.keywords if keyword.arg == "mode"]
    if mode_arg is not None:
        modes.append(mode_arg)
    match modes:
        case []:
            mode = "r"
        case [ast.Constant(value=str(mode))]:
            pass
        case _:
            return None
    others = frozenset(keyword.arg for keyword in call.keywords if keyword.arg != "mode")
    if mode in TEXT_MODES and None not in others and others <= TEXT_KEYWORDS:
        return "read_text"
    return "read_bytes" if mode in BINARY_MODES and not others else None


def _keeps_meaning(path: ast.expr, view: SemanticView) -> bool:
    """`Path(path)` names the same file as `open(path)` would."""
    match path:
        case ast.Constant(value=str(text)):
            return bool(text) and "\\" not in text and PurePosixPath(text).as_posix() == text
        case _:
            t = view.type_of(path)
            return isinstance(t, NamedT) and t.fullname in PATH_CLASSES


def _deleted(
    ctx: FileContext, call: ast.Call, path: ast.expr, outer: ast.Call
) -> tuple[Span, ...] | None:
    """What the fix replaces: `open(`, then from the path to the first keyword kept
    (`encoding`, `errors`) or the end, then from the last kept keyword to the end. None if
    a stretch spans lines, or the mode keyword sits between kept ones."""
    kept = [i for i, keyword in enumerate(call.keywords) if keyword.arg != "mode"]
    if kept and kept[-1] - kept[0] != len(kept) - 1:
        return None
    start, path_span, end = ctx.span(call), ctx.span(path), ctx.span(outer)
    points = [(start.line, start.col), (path_span.line, path_span.col)]
    points.append((path_span.end_line, path_span.end_col))
    if kept:
        first, last = ctx.span(call.keywords[kept[0]]), ctx.span(call.keywords[kept[-1]])
        points += [(first.line, first.col), (last.end_line, last.end_col)]
    points.append((end.end_line, end.end_col))
    stretches = tuple(
        Span(ctx.path, line, col, end_line, end_col)
        for (line, col), (end_line, end_col) in zip(points[::2], points[1::2], strict=True)
    )
    return None if any(s.line != s.end_line for s in stretches) else stretches
