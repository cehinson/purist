"""What rules share to build autofixes: naming an import, adding `Final`, finding the
names a scope binds. Core."""

import ast
from typing import Final

from purist.model import Autofix
from purist.syntax.context import FileContext, import_bindings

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
    name: str, modules: tuple[str, ...], at: ast.stmt | ast.expr, ctx: FileContext
) -> tuple[str, frozenset[str]] | None:
    """How to write `<module>.<name>` at `at`, and what to import for it: an existing import
    of the name or of one of `modules` as written, else an import from the first of
    `modules`. None if the plain name already means something else here.

    Only the module's own imports above `at` count: one inside a function, under
    `if TYPE_CHECKING:` or further down isn't there when `at` runs."""
    above = (stmt for stmt in ctx.tree.body if stmt.lineno < at.lineno)
    imports = sorted(dict(import_bindings(above, ctx)).items())
    wanted = {f"{module}.{name}" for module in modules}
    for local, target in imports:
        if target in wanted:
            return local, frozenset()
    for local, target in imports:
        if target in modules:
            return f"{local}.{name}", frozenset()
    if name in ctx.bound_names:
        return None
    return name, frozenset({f"{modules[0]}.{name}"})


def add_final(stmt: ast.Assign | ast.AnnAssign, ctx: FileContext) -> Autofix | None:
    """`X = v` to `X: Final = v`, or `X: T = v` to `X: Final[T] = v`. None if `Final` can't
    be named here."""
    named = importable_name("Final", TYPING_MODULES, stmt, ctx)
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
