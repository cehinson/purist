"""Apply autofixes to source text. Core: text and diagnostics in, text out."""

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import final

from strictpy.model.diagnostics import Diagnostic, Edit, Span, sort_key


@final
@dataclass(frozen=True, slots=True)
class Fixed:
    """A file's text after fixing, and how many diagnostics the fixes resolved."""

    text: str
    count: int


def fix_source(path: str, text: str, diagnostics: Iterable[Diagnostic]) -> Fixed:
    """`text` with the autofixes of `diagnostics` applied.

    A fix is all or nothing: one that overlaps a fix already chosen is left for the next
    run. Names the chosen fixes need are imported with one edit for the whole file.
    """
    chosen: list[Edit] = []
    imports: set[str] = set()
    count = 0
    for diagnostic in sorted(diagnostics, key=sort_key):
        autofix = diagnostic.autofix
        if autofix is None:
            continue
        new = tuple(edit for edit in autofix.edits if edit not in chosen)
        if any(_overlap(edit, other) for edit in new for other in chosen):
            continue
        chosen.extend(new)
        imports.update(autofix.imports)
        count += 1
    if count == 0:
        return Fixed(text, 0)
    edits = (*chosen, *import_edits(path, ast.parse(text), frozenset(imports)))
    return Fixed(apply_edits(text, edits), count)


def apply_edits(text: str, edits: Sequence[Edit]) -> str:
    """Apply non-overlapping edits. Insertions at the same point keep their order."""
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def offset(line: int, col: int) -> int:
        if line > len(lines):
            return len(text)
        source = lines[line - 1]
        return starts[line - 1] + len(source.encode("utf-8")[:col].decode("utf-8"))

    located = sorted(
        (
            (offset(e.span.line, e.span.col), offset(e.span.end_line, e.span.end_col), i, e.text)
            for i, e in enumerate(edits)
        ),
        key=lambda item: (item[0], item[2]),
    )
    result = text
    for start, end, _, replacement in reversed(located):
        needs_newline = start == len(result) and result and not result.endswith("\n")
        result = result[:start] + ("\n" if needs_newline else "") + replacement + result[end:]
    return result


def import_edits(path: str, tree: ast.Module, names: frozenset[str]) -> tuple[Edit, ...]:
    """Edits importing `names` (`typing.Final`): extend a one-line `from` import of the same
    module, or add one after the file's leading imports."""
    by_module: dict[str, set[str]] = {}
    for name in names:
        module, _, attr = name.rpartition(".")
        by_module.setdefault(module, set()).add(attr)
    return tuple(
        _import_edit(path, tree, module, frozenset(attrs))
        for module, attrs in sorted(by_module.items())
    )


def _import_edit(path: str, tree: ast.Module, module: str, attrs: frozenset[str]) -> Edit:
    for stmt in tree.body:
        match stmt:
            case ast.ImportFrom(module=found, level=0, names=aliases) if (
                found == module
                and stmt.lineno == stmt.end_lineno
                and all(alias.name != "*" for alias in aliases)
            ):
                present = {alias.name for alias in aliases}
                parts = [_alias(alias) for alias in aliases]
                parts += [attr for attr in attrs if attr not in present]
                span = Span(
                    path, stmt.lineno, stmt.col_offset, stmt.lineno, stmt.end_col_offset or 0
                )
                return Edit(span, f"from {module} import {', '.join(sorted(parts, key=_order))}")
            case _:
                pass
    line = _after_leading_imports(tree)
    text = f"from {module} import {', '.join(sorted(attrs, key=_order))}\n"
    return Edit(Span(path, line, 0, line, 0), text)


def _alias(alias: ast.alias) -> str:
    return alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"


def _order(name: str) -> tuple[int, str]:
    """isort's order by type: CONSTANTS, then Classes, then functions."""
    if name.isupper() and len(name) > 1:
        return (0, name)
    return (1, name) if name[:1].isupper() else (2, name)


def _after_leading_imports(tree: ast.Module) -> int:
    """The line after the module docstring and the imports that follow it; with neither,
    the first statement's line, so a shebang or header comment stays on top."""
    first = tree.body[0] if tree.body else None
    decorators = getattr(first, "decorator_list", [])
    line = min((first.lineno, *(d.lineno for d in decorators))) if first is not None else 1
    for index, stmt in enumerate(tree.body):
        is_docstring = (
            index == 0
            and isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Constant)
            and isinstance(stmt.value.value, str)
        )
        if not (is_docstring or isinstance(stmt, ast.Import | ast.ImportFrom)):
            break
        line = (stmt.end_lineno or stmt.lineno) + 1
    return line


def _overlap(a: Edit, b: Edit) -> bool:
    a_start, a_end = (a.span.line, a.span.col), (a.span.end_line, a.span.end_col)
    b_start, b_end = (b.span.line, b.span.col), (b.span.end_line, b.span.end_col)
    return a_start < b_end and b_start < a_end
