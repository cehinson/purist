"""What rules share to build autofixes: naming an import, adding `Final`, finding the
names a scope binds. Core."""

import ast
from typing import Final

from strictpy.model.diagnostics import Autofix
from strictpy.syntax.context import FileContext

NESTED_SCOPES: Final = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.Lambda,
    ast.ClassDef,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
)
TYPING_MODULES: Final = ("typing", "typing_extensions")


def importable_name(
    name: str, modules: tuple[str, ...], ctx: FileContext
) -> tuple[str, frozenset[str]] | None:
    """How to write `<module>.<name>` in this file, and what must be imported for it.

    An existing import of the name, or of one of `modules`, is used as written. Otherwise
    the name is imported from the first of `modules`. None if the plain name already means
    something else here.
    """
    wanted = {f"{module}.{name}" for module in modules}
    for local, target in sorted(ctx.imports.items()):
        if target in wanted:
            return local, frozenset()
    for local, target in sorted(ctx.imports.items()):
        if target in modules:
            return f"{local}.{name}", frozenset()
    if name in ctx.bound_names:
        return None
    return name, frozenset({f"{modules[0]}.{name}"})


def add_final(stmt: ast.Assign | ast.AnnAssign, ctx: FileContext) -> Autofix | None:
    """`X = v` to `X: Final = v`, or `X: T = v` to `X: Final[T] = v`. None if `Final` can't
    be named here."""
    named = importable_name("Final", TYPING_MODULES, ctx)
    if named is None:
        return None
    written, imports = named
    if isinstance(stmt, ast.AnnAssign):
        edits = (
            ctx.insert_at_start(stmt.annotation, f"{written}["),
            ctx.insert_at_end(stmt.annotation, "]"),
        )
        return Autofix(edits, imports)
    return Autofix((ctx.insert_at_end(stmt.targets[0], f": {written}"),), imports)


def scope_nodes(node: ast.AST) -> tuple[ast.AST, ...]:
    """Nodes below `node` whose bindings land in its scope (not inside defs, classes or
    comprehensions)."""
    return tuple(
        found
        for child in ast.iter_child_nodes(node)
        for found in (
            (child,) if isinstance(child, NESTED_SCOPES) else (child, *scope_nodes(child))
        )
    )


def bound_by(node: ast.AST) -> tuple[str, ...]:
    """The names `node` binds in its own scope."""
    match node:
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
            return (name,)
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
            return (name,)
        case ast.alias(name=name, asname=asname):
            return (asname or name.split(".")[0],)
        case _:
            return ()
