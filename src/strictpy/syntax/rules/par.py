"""PAR: work handed to threads and processes shares nothing mutable. Core."""

import ast
from typing import Final

from strictpy.config.model import Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import (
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
)
from strictpy.semantic.purity import CallSite, Impure
from strictpy.semantic.view import SemanticView
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule

EXECUTOR_BASES: Final = frozenset(
    {"concurrent.futures._base.Executor", "multiprocessing.pool.Pool"}
)
SUBMIT_METHODS: Final = frozenset({"submit", "apply", "apply_async"})
MAP_METHODS: Final = frozenset({"map", "map_async", "imap", "imap_unordered", "starmap"})
WORKER_CONSTRUCTORS: Final = frozenset({"threading.Thread", "multiprocessing.Process"})

PAR001: Final = RuleMeta(
    id="PAR001",
    title="Work sent to threads and processes is pure",
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.GRAPH,
    why="pure work can't race on shared state; impure work run in parallel can.",
    fix="send a core (pure) function, and do the effects in the shell after the results return.",
)
PAR002: Final = RuleMeta(
    id="PAR002",
    title="Arguments to worker threads and processes are deeply immutable",
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.TYPED,
    why="a mutable argument is shared between workers, which is a data race.",
    fix="pass immutable values: `tuple(...)`, `frozenset(...)`, frozen dataclasses.",
)


def _is_executor(t: TypeRef | None, view: SemanticView) -> bool:
    if not isinstance(t, NamedT):
        return False
    facts = view.class_facts(t.fullname)
    ancestors = (t.fullname,) if facts is None else facts.ancestors
    return any(base in EXECUTOR_BASES for base in ancestors)


def _elements(t: TypeRef) -> tuple[TypeRef, ...]:
    """What a worker receives from an iterable of this type, one item at a time."""
    match t:
        case TupleT(items=items):
            return items
        case NamedT(args=(first, *_)):
            return (first,)
        case (
            NamedT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return ()


def _unpack(argument: ast.expr) -> tuple[ast.expr, ...]:
    """A literal `(a, b)` or `{"k": v}` passes its items; anything else passes itself."""
    match argument:
        case ast.Tuple(elts=elements) | ast.List(elts=elements):
            return tuple(elements)
        case ast.Dict(values=values):
            return tuple(values)
        case _:
            return (argument,)


def _shared_arguments(call: ast.Call, ctx: FileContext, view: SemanticView) -> tuple[ast.expr, ...]:
    """The argument expressions whose values reach the worker as-is."""
    match call.func:
        case ast.Attribute(value=receiver, attr=method) if method in SUBMIT_METHODS and (
            _is_executor(view.type_of(receiver), view)
        ):
            return (*call.args[1:], *(k.value for k in call.keywords))
        case ast.Attribute(attr="run_in_executor"):
            return tuple(call.args[2:])
        case func if ctx.qualified_name(func) == "asyncio.to_thread":
            return tuple(call.args[1:])
        case func if ctx.qualified_name(func) in WORKER_CONSTRUCTORS:
            return tuple(k.value for k in call.keywords if k.arg in {"args", "kwargs"})
        case _:
            return ()


def _mapped_iterables(call: ast.Call, view: SemanticView) -> tuple[ast.expr, ...]:
    match call.func:
        case ast.Attribute(value=receiver, attr=method) if method in MAP_METHODS and (
            _is_executor(view.type_of(receiver), view)
        ):
            return tuple(call.args[1:])
        case _:
            return ()


def _check_worker_arguments(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    view = ctx.semantic
    if view is None or not isinstance(node, ast.Call):
        return ()
    judge = view.judge
    found: list[Diagnostic] = []
    for argument in (a for shared in _shared_arguments(node, ctx, view) for a in _unpack(shared)):
        t = view.type_of(argument)
        if t is not None and not judge.is_deeply_immutable(t):
            what = (
                f"`{ast.unparse(argument)}` is passed to a worker with mutable type "
                f"`{judge.describe(t)}`"
            )
            found.append(ctx.diagnostic(PAR002, argument, what))
    for iterable in _mapped_iterables(node, view):
        t = view.type_of(iterable)
        for item in () if t is None else _elements(t):
            if not judge.is_deeply_immutable(item):
                what = (
                    f"items of `{ast.unparse(iterable)}` go to workers with mutable type "
                    f"`{judge.describe(item)}`"
                )
                found.append(ctx.diagnostic(PAR002, iterable, what))
                break
    return tuple(found)


def _worker_function(call: ast.Call, ctx: FileContext, view: SemanticView) -> ast.expr | None:
    """The function expression a call hands to a worker, if this call starts one."""
    match call.func:
        case ast.Attribute(value=receiver, attr=method) if (
            method in SUBMIT_METHODS | MAP_METHODS and _is_executor(view.type_of(receiver), view)
        ):
            return call.args[0] if call.args else None
        case ast.Attribute(attr="run_in_executor"):
            return call.args[1] if len(call.args) > 1 else None
        case func if ctx.qualified_name(func) == "asyncio.to_thread":
            return call.args[0] if call.args else None
        case func if ctx.qualified_name(func) in WORKER_CONSTRUCTORS:
            targets = tuple(k.value for k in call.keywords if k.arg == "target")
            return targets[0] if targets else None
        case _:
            return None


def _check_worker_function(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    view = ctx.semantic
    purity = None if view is None else view.purity
    if view is None or purity is None or not isinstance(node, ast.Call):
        return ()
    function = _worker_function(node, ctx, view)
    callee = None if function is None else view.definition_of(function)
    if function is None or callee is None:
        return ()
    site = CallSite(callee, ast.unparse(function), ctx.span(function))
    if not isinstance(purity.of_call(site), Impure):
        return ()
    what = f"`{site.shown}` runs on a worker and is impure: {purity.explain(site)}"
    return (ctx.diagnostic(PAR001, function, what),)


RULES: Final = (
    SyntaxRule(meta=PAR001, node_types=(ast.Call,), check=_check_worker_function),
    SyntaxRule(meta=PAR002, node_types=(ast.Call,), check=_check_worker_arguments),
)
