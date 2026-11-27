"""SUM: closed types. Only interfaces may be subclassed. Core."""

import ast
from typing import Final

from strictpy.config.model import ALL_ZONES
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.classes import base_name, class_entries
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule

SUM004: Final = RuleMeta(
    id="SUM004",
    title="No open class hierarchies",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="inheriting from a concrete class spreads behavior across files and keeps types open.",
    fix="share behavior by composition; model variants as a union of final classes; "
    "use a Protocol for interfaces.",
)


def _resolve_base(base: ast.expr, ctx: FileContext) -> str | None:
    target = base.value if isinstance(base, ast.Subscript) else base
    if isinstance(target, ast.Name) and target.id not in ctx.imports:
        return f"{ctx.module}.{target.id}"
    return base_name(base, ctx)


def _check_subclass(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not isinstance(node, ast.ClassDef) or not node.bases:
        return ()
    index = ctx.index.merged(class_entries(ctx))
    found: list[Diagnostic] = []
    for base in node.bases:
        name = _resolve_base(base, ctx)
        entry = None if name is None else index.classes.get(name)
        if entry is not None and not entry.subclassable:
            what = f"`{node.name}` inherits from {entry.kind.value} `{ast.unparse(base)}`"
            found.append(ctx.diagnostic(SUM004, node, what))
    return tuple(found)


RULES: Final = (SyntaxRule(meta=SUM004, node_types=(ast.ClassDef,), check=_check_subclass),)
