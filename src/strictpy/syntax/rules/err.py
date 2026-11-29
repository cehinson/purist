"""ERR: errors are specific, and domain failures are values. Core."""

import ast
from typing import Final

from strictpy.config.model import NOT_ROOT, PURE_ZONES, ProjectKind, RaisePolicy, Zone
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import Diagnostics, on

BROAD_EXCEPTIONS: Final = frozenset({"builtins.Exception", "builtins.BaseException"})
PROGRAMMER_ERRORS: Final = frozenset({"builtins.AssertionError", "builtins.NotImplementedError"})
PRECONDITIONS: Final = frozenset({"builtins.ValueError", "builtins.TypeError"})
"""Python's errors for an argument a function doesn't accept (`raise_policy`)."""
IMPORT_ERRORS: Final = frozenset({"builtins.ImportError", "builtins.ModuleNotFoundError"})
VALIDATORS: Final = frozenset({"field_validator", "model_validator", "validator", "root_validator"})
"""pydantic decorators whose functions may raise `ValueError`, like `__post_init__`."""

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
    fix="return a union of outcomes, e.g. `-> Withdrawn | Insufficient`. If this rejects an "
    "argument the function doesn't accept, take a validated type instead, or set "
    '`raise_policy = "preconditions"` to allow `ValueError` and `TypeError`. For an API '
    "that raises by design (an `unwrap()`), list the exception in `allowed_raises`.",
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
    fix="catch the specific exceptions you can handle here, or log the traceback "
    "(`logger.exception(...)`) or re-raise.",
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
    # A boundary that logs the traceback (cleanup, one item of a batch) hides nothing.
    return () if _reports(node) else _broad(node, ctx, ERR004)


def _validates(function: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext) -> bool:
    """`__post_init__` or a pydantic validator: code that rejects a value breaking an invariant."""
    if function.name == "__post_init__":
        return True
    for decorator in function.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = ctx.qualified_name(target) or ""
        if name.startswith("pydantic.") and name.rsplit(".", 1)[-1] in VALIDATORS:
            return True
    return False


def _reports(handler: ast.ExceptHandler) -> bool:
    """The handler re-raises or logs the traceback, so the failure stays visible."""
    for node in (n for stmt in handler.body for n in ast.walk(stmt)):
        match node:
            case ast.Raise() | ast.Call(func=ast.Attribute(attr="exception")):
                return True
            case ast.Call(keywords=keywords) if any(k.arg == "exc_info" for k in keywords):
                return True
            case _:
                pass
    return False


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
    config = ctx.config
    preconditions = config.raise_policy is RaisePolicy.PRECONDITIONS and name in PRECONDITIONS
    if name in PROGRAMMER_ERRORS or name in config.allowed_raises or preconditions:
        return ()
    function = ctx.enclosing_function(node)
    if name == "builtins.ValueError" and function is not None and _validates(function, ctx):
        return ()
    shown = ast.unparse(exc.func if isinstance(exc, ast.Call) else exc)
    return (ctx.diagnostic(ERR002, node, f"raises `{shown}` in {ctx.zone.value} code"),)


def _marks_missing(handler: ast.ExceptHandler) -> bool:
    """`except ImportError: brotli = None`: an optional extra is absent, and the library
    checks for it where it is used. Nothing takes its place, unlike `import json`."""
    return all(
        isinstance(stmt, ast.Pass)
        or (
            isinstance(stmt, ast.Assign | ast.AnnAssign)
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value in (None, False)
        )
        for stmt in handler.body
    )


def _check_import_fallback(node: ast.Try, ctx: FileContext) -> Diagnostics:
    imports = any(isinstance(stmt, ast.Import | ast.ImportFrom) for stmt in node.body)
    # A handler that ends by raising (`raise ImportError("pip install x") from e`) only
    # improves the error; it is not a fallback.
    optional_ok = ctx.config.kind is ProjectKind.LIBRARY
    falls_back = any(
        name in IMPORT_ERRORS
        and not isinstance(handler.body[-1], ast.Raise)
        and not (optional_ok and _marks_missing(handler))
        for handler in node.handlers
        for name in caught_names(handler, ctx)
    )
    if not (imports and falls_back):
        return ()
    return (ctx.diagnostic(ERR003, node, "import wrapped in `except ImportError`"),)


RULES: Final = (
    on(ERR001, ast.ExceptHandler, _check_broad_pure),
    on(ERR002, ast.Raise, _check_raise),
    on(ERR003, ast.Try, _check_import_fallback),
    on(ERR004, ast.ExceptHandler, _check_broad_shell),
)
