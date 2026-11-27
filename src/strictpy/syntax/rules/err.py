"""ERR: errors are specific, and domain failures are values. Core."""

import ast
from typing import Final

from strictpy.config.model import NOT_ROOT, PURE_ZONES, Zone
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import Diagnostics, on

BROAD_EXCEPTIONS: Final = frozenset({"builtins.Exception", "builtins.BaseException"})
PROGRAMMER_ERRORS: Final = frozenset({"builtins.AssertionError", "builtins.NotImplementedError"})
IMPORT_ERRORS: Final = frozenset({"builtins.ImportError", "builtins.ModuleNotFoundError"})

ERR001: Final = RuleMeta(
    id="ERR001",
    title="No broad except in core and kernel",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="catching everything turns bugs into wrong results.",
    fix="catch the specific exception you can handle, or let it propagate.",
)
ERR002: Final = RuleMeta(
    id="ERR002",
    title="Raise only programmer errors in core and kernel",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="domain failures are part of a function's result and belong in its return type.",
    fix="return a union of outcomes, e.g. `-> Withdrawn | Insufficient`.",
)
ERR003: Final = RuleMeta(
    id="ERR003",
    title="No import fallbacks",
    zones=NOT_ROOT,
    level=Level.SYNTAX,
    why="a silent fallback makes behavior depend on what happens to be installed.",
    fix="depend on one module; choose implementations in the composition root.",
)
ERR004: Final = RuleMeta(
    id="ERR004",
    title="No catch-alls in the shell",
    zones=frozenset({Zone.SHELL}),
    level=Level.SYNTAX,
    why="a catch-all hides failures; the one crash handler belongs at the entry point.",
    fix="catch the specific exceptions you can handle here.",
)


def caught_names(handler: ast.ExceptHandler, ctx: FileContext) -> tuple[str | None, ...]:
    """Qualified names an except clause catches. Bare `except:` gives `builtins.BaseException`."""
    match handler.type:
        case None:
            return ("builtins.BaseException",)
        case ast.Tuple(elts=elements):
            return tuple(ctx.qualified_name(element) for element in elements)
        case caught:
            return (ctx.qualified_name(caught),)


def _broad(node: ast.ExceptHandler, ctx: FileContext, meta: RuleMeta) -> Diagnostics:
    broad = tuple(name for name in caught_names(node, ctx) if name in BROAD_EXCEPTIONS)
    if not broad:
        return ()
    shown = (
        "bare `except:`" if node.type is None else f"`except {broad[0].removeprefix('builtins.')}`"
    )
    return (ctx.diagnostic(meta, node, f"{shown} in {ctx.zone.value} code"),)


def _check_broad_pure(node: ast.ExceptHandler, ctx: FileContext) -> Diagnostics:
    return _broad(node, ctx, ERR001)


def _check_broad_shell(node: ast.ExceptHandler, ctx: FileContext) -> Diagnostics:
    return _broad(node, ctx, ERR004)


def _raised_name(exc: ast.expr, ctx: FileContext) -> str | None:
    match exc:
        case ast.Call(func=func):
            return ctx.qualified_name(func)
        case _:
            return ctx.qualified_name(exc)


def _check_raise(node: ast.Raise, ctx: FileContext) -> Diagnostics:
    exc = node.exc
    if exc is None:
        return ()  # a bare re-raise
    name = _raised_name(exc, ctx)
    if name in PROGRAMMER_ERRORS:
        return ()
    function = ctx.enclosing_function(node)
    in_post_init = function is not None and function.name == "__post_init__"
    if in_post_init and name == "builtins.ValueError":
        return ()
    shown = ast.unparse(exc.func if isinstance(exc, ast.Call) else exc)
    return (ctx.diagnostic(ERR002, node, f"raises `{shown}` in {ctx.zone.value} code"),)


def _check_import_fallback(node: ast.Try, ctx: FileContext) -> Diagnostics:
    imports = any(isinstance(stmt, ast.Import | ast.ImportFrom) for stmt in node.body)
    catches = any(
        name in IMPORT_ERRORS for handler in node.handlers for name in caught_names(handler, ctx)
    )
    if not (imports and catches):
        return ()
    return (ctx.diagnostic(ERR003, node, "import wrapped in `except ImportError`"),)


RULES: Final = (
    on(ERR001, ast.ExceptHandler, _check_broad_pure),
    on(ERR002, ast.Raise, _check_raise),
    on(ERR003, ast.Try, _check_import_fallback),
    on(ERR004, ast.ExceptHandler, _check_broad_shell),
)
