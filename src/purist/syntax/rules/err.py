"""ERR: errors are specific, and domain failures are values. Core."""

import ast
from typing import Final

from purist.config.model import NOT_ROOT, PURE_ZONES, ProjectKind, RaisePolicy, Zone
from purist.model.rules import Level, RuleMeta
from purist.semantic.facts import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    as_named,
)
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on, on_typed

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
    in_tests=False,
    title="No import fallbacks",
    zones=NOT_ROOT,
    level=Level.SYNTAX,
    why="a silent fallback makes behavior depend on what happens to be installed.",
    fix="depend on one module; choose implementations in the composition root.",
)
ERR004: Final = RuleMeta(
    id="ERR004",
    in_tests=False,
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


ERR005: Final = RuleMeta(
    id="ERR005",
    title="No hidden raises in core",
    in_tests=False,
    opt_in=True,
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="`table[key]`, `next(items)` and `int(text)` raise when the input isn't what was "
    "hoped: a failure ERR002 would want in the return type, hidden in an expression.",
    fix="use the total form and handle the missing case: `table.get(key)`, "
    "`next(items, None)`, or parse `text` in the shell and pass the number in.",
)
LOOKUP_RAISES: Final = frozenset(
    {
        "builtins.dict",
        "collections.OrderedDict",
        "collections.abc.Mapping",
        "collections.abc.MutableMapping",
        "types.MappingProxyType",
        "typing.Mapping",
        "typing.MutableMapping",
    }
)
"""Mappings whose `[key]` raises `KeyError` (not `defaultdict` or `Counter`)."""
INDEX_RAISES: Final = frozenset({"builtins.str", "builtins.bytes", "builtins.list"})
PARSES: Final = frozenset({"builtins.int", "builtins.float"})


def _named(t: TypeRef | None) -> str | None:
    named = as_named(t)
    return None if named is None else named.fullname


def _index_raises(t: TypeRef | None) -> bool:
    """`.index()` on it raises `ValueError` when the item isn't there."""
    match t:
        case TupleT():
            return True
        case NamedT(fullname=name):
            return name in INDEX_RAISES
        case (
            UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return False


def _guarded(node: ast.Subscript, ctx: FileContext) -> bool:
    """Inside `if key in table:` (or its `x if key in table else y`)."""
    shown = (ast.unparse(node.slice), ast.unparse(node.value))
    for ancestor in ctx.ancestors(node):
        if isinstance(ancestor, ast.If | ast.IfExp):
            for test in ast.walk(ancestor.test):
                if (
                    isinstance(test, ast.Compare)
                    and isinstance(test.ops[0], ast.In)
                    and (ast.unparse(test.left), ast.unparse(test.comparators[0])) == shown
                ):
                    return True
    return False


def _check_hidden_lookup(node: ast.Subscript, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if not isinstance(node.ctx, ast.Load) or _guarded(node, ctx):
        return ()
    if _named(view.type_of(node.value)) not in LOOKUP_RAISES:
        return ()
    what = f"`{ast.unparse(node)}` raises `KeyError` when the key is missing"
    return (ctx.diagnostic(ERR005, node, what),)


def _check_hidden_raise_call(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    name = ctx.qualified_name(node.func)
    what = None
    match node.func:
        case _ if name == "builtins.next" and len(node.args) == 1:
            what = "`next()` without a default raises `StopIteration` when nothing is left"
        case _ if name in PARSES and len(node.args) == 1:
            if _named(view.type_of(node.args[0])) == "builtins.str":
                shown = name.removeprefix("builtins.")
                what = f"`{shown}()` of a string raises `ValueError` when it isn't a number"
        case ast.Attribute(value=receiver, attr="index"):
            if _index_raises(view.type_of(receiver)):
                what = "`.index()` raises `ValueError` when the item isn't there"
        case _:
            pass
    return () if what is None else (ctx.diagnostic(ERR005, node, what),)


RULES: Final = (
    on(ERR001, ast.ExceptHandler, _check_broad_pure),
    on_typed(ERR005, ast.Subscript, _check_hidden_lookup),
    on_typed(ERR005, ast.Call, _check_hidden_raise_call),
    on(ERR002, ast.Raise, _check_raise),
    on(ERR003, ast.Try, _check_import_fallback),
    on(ERR004, ast.ExceptHandler, _check_broad_shell),
)
