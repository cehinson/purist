"""Apply autofixes to source text. Core: text and diagnostics in, text out."""

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import final

from purist.model import Diagnostic, Edit, Span, sort_key, split_lines


@final
@dataclass(frozen=True, slots=True)
class Fixed:
    """A file's text after fixing, and the diagnostics the fixes resolved."""

    text: str
    fixed: tuple[Diagnostic, ...]


def fix_source(
    path: str,
    text: str,
    diagnostics: Iterable[Diagnostic],
    stdlib: frozenset[str],
) -> Fixed:
    """`text` with the autofixes of `diagnostics` applied (see `fix_edits`)."""
    edits, fixed = fix_edits(path, text, diagnostics, stdlib)
    return Fixed(apply_edits(text, edits) if fixed else text, fixed)


def fix_edits(
    path: str,
    text: str,
    diagnostics: Iterable[Diagnostic],
    stdlib: frozenset[str],
) -> tuple[tuple[Edit, ...], tuple[Diagnostic, ...]]:
    """The edits that apply the autofixes of `diagnostics` to `text`, and what they fix.

    A fix overlapping one already chosen waits for the next run. Imports the fixes need
    are added in one edit; `stdlib` names the standard library's top-level modules.
    """
    chosen: list[Edit] = []
    imports: set[str] = set()
    fixed: list[Diagnostic] = []
    for diagnostic in sorted(diagnostics, key=sort_key):
        autofix = diagnostic.autofix
        if autofix is None:
            continue
        new = tuple(edit for edit in autofix.edits if edit not in chosen)
        if any(_overlap(edit, other) for edit in new for other in chosen):
            continue
        chosen.extend(new)
        imports.update(autofix.imports)
        fixed.append(diagnostic)
    if not fixed:
        return (), ()
    first = min(edit.span.line for edit in chosen)
    added = import_edits(path, ast.parse(text), frozenset(imports), stdlib, before=first)
    edits = (*chosen, *added)
    return edits, tuple(fixed)


def apply_edits(text: str, edits: Sequence[Edit]) -> str:
    """Apply non-overlapping edits. Insertions at the same point keep their order."""
    lines = split_lines(text)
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


def import_edits(
    path: str,
    tree: ast.Module,
    names: frozenset[str],
    stdlib: frozenset[str],
    *,
    before: int,
) -> tuple[Edit, ...]:
    """Edits importing `names` (`typing.Final`): extend a one-line `from` import of the same
    module above line `before`, where the names are first used, or add one where isort
    would put it (see `_new_import_line`)."""
    by_module: dict[str, set[str]] = {}
    for name in names:
        module, _, attr = name.rpartition(".")
        by_module.setdefault(module, set()).add(attr)
    above = tuple(stmt for stmt in tree.body if stmt.lineno < before)
    return tuple(
        _extended_import(path, above, module, frozenset(attrs))
        or _new_import(path, tree, module, frozenset(attrs), stdlib)
        for module, attrs in sorted(by_module.items())
    )


def _extended_import(
    path: str, statements: tuple[ast.stmt, ...], module: str, attrs: frozenset[str]
) -> Edit | None:
    """`attrs` added to the first one-line `from <module> import` among `statements`."""
    for stmt in statements:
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
    return None


def _new_import(
    path: str, tree: ast.Module, module: str, attrs: frozenset[str], stdlib: frozenset[str]
) -> Edit:
    text = f"from {module} import {', '.join(sorted(attrs, key=_order))}\n"
    line, own_block = _new_import_line(tree, module, stdlib)
    return Edit(Span(path, line, 0, line, 0), text + ("\n" if own_block else ""))


type Block = tuple[ast.Import | ast.ImportFrom, ...]


def _new_import_line(tree: ast.Module, module: str, stdlib: frozenset[str]) -> tuple[int, bool]:
    """Where to insert `from <module> import ...`, and whether it starts its own block.

    A stdlib import joins the stdlib block in isort order; without one it gets its own,
    before the first non-`__future__` block; without imports, it goes after the docstring.
    """
    blocks = _leading_import_blocks(tree)
    is_stdlib = module.split(".", maxsplit=1)[0] in stdlib
    key = (1, module.lower())
    for block in blocks:
        tops = frozenset(_top(stmt) for stmt in block)
        if is_stdlib and tops <= stdlib and tops != {"__future__"}:
            after = tuple(stmt for stmt in block if _sort_key(stmt) > key)
            if after:
                return after[0].lineno, False
            return (block[-1].end_lineno or block[-1].lineno) + 1, False
    others = tuple(block for block in blocks if any(_top(s) != "__future__" for s in block))
    if is_stdlib and others:
        return others[0][0].lineno, True
    return _after_leading_imports(tree), False


def _leading_import_blocks(tree: ast.Module) -> tuple[Block, ...]:
    """The imports at the top of the module, grouped by blank lines."""
    blocks: list[list[ast.Import | ast.ImportFrom]] = []
    body = tree.body[1:] if _has_docstring(tree) else tree.body
    for stmt in body:
        if not isinstance(stmt, ast.Import | ast.ImportFrom):
            break
        previous = blocks[-1][-1] if blocks else None
        if previous is not None and stmt.lineno == (previous.end_lineno or previous.lineno) + 1:
            blocks[-1].append(stmt)
        else:
            blocks.append([stmt])
    return tuple(tuple(block) for block in blocks)


def _top(stmt: ast.Import | ast.ImportFrom) -> str:
    """The top-level module an import statement names; "" for relative imports."""
    match stmt:
        case ast.Import(names=aliases):
            return aliases[0].name.split(".", maxsplit=1)[0]
        case ast.ImportFrom(module=module, level=level):
            return "" if level or module is None else module.split(".", maxsplit=1)[0]


def _sort_key(stmt: ast.Import | ast.ImportFrom) -> tuple[int, str]:
    match stmt:
        case ast.Import(names=aliases):
            return (0, aliases[0].name.lower())
        case ast.ImportFrom(module=module):
            return (1, (module or "").lower())


def _has_docstring(tree: ast.Module) -> bool:
    first = tree.body[0] if tree.body else None
    return (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    )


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
