"""PAR: work handed to threads and processes shares nothing mutable, and what is made to
be shared is shared. Core."""

import ast
import itertools
from dataclasses import dataclass
from enum import Enum
from typing import Final, final

from purist.config.model import ALL_ZONES, Zone
from purist.model.diagnostics import Diagnostic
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
    as_class_object,
    as_named,
)
from purist.semantic.properties import with_reason
from purist.semantic.purity import CallSite, PurityTable, is_impure
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext, FunctionNode
from purist.syntax.engine import Diagnostics, on_graph, on_typed

EXECUTOR_BASES: Final = frozenset(
    {"concurrent.futures._base.Executor", "multiprocessing.pool.Pool"}
)
SUBMIT_METHODS: Final = frozenset({"submit", "apply", "apply_async"})
MAP_METHODS: Final = frozenset({"map", "map_async", "imap", "imap_unordered", "starmap"})
WORKER_CONSTRUCTORS: Final = frozenset({"threading.Thread", "multiprocessing.Process"})
PAR001: Final = RuleMeta(
    id="PAR001",
    title="Work sent to threads and processes is pure",
    in_tests=False,
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.GRAPH,
    why="pure work can't race on shared state; impure work run in parallel can.",
    fix="send a core (pure) function, and do the effects in the shell after the results return.",
)
PAR002: Final = RuleMeta(
    id="PAR002",
    title="Arguments to that work are deeply immutable",
    in_tests=False,
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.TYPED,
    why="a mutable argument is shared between workers, which is a data race.",
    fix="pass immutable values: `tuple(...)`, `frozenset(...)`, frozen dataclasses.",
)


PAR003: Final = RuleMeta(
    id="PAR003",
    title="Shared objects are shared",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a lock, event or queue coordinates only the code that holds the same instance; one "
    "made for a single call has no other holder, so it guards or signals nothing.",
    fix="make it once where its users are wired together (the composition root, or the "
    "`__init__` of the object that owns it) and pass it in.",
)


def _is_executor(t: TypeRef | None, view: SemanticView) -> bool:
    named = as_named(t)
    if named is None:
        return False
    facts = view.class_facts(named.fullname)
    ancestors = (named.fullname,) if facts is None else facts.ancestors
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


def _check_worker_arguments(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    found: list[Diagnostic] = []
    for argument in (a for shared in _shared_arguments(node, ctx, view) for a in _unpack(shared)):
        t = view.type_of(argument)
        shared = t is not None and view.judge.is_shared(t)
        reason = None if t is None or shared else judge.mutable_reason(t)
        if t is not None and reason is not None:
            what = (
                f"`{ast.unparse(argument)}` is passed to a worker with mutable type "
                f"`{judge.describe(t)}`"
            )
            found.append(ctx.diagnostic(PAR002, argument, with_reason(what, reason)))
    for iterable in _mapped_iterables(node, view):
        t = view.type_of(iterable)
        for item in () if t is None else _elements(t):
            reason = judge.mutable_reason(item)
            if reason is not None:
                what = (
                    f"items of `{ast.unparse(iterable)}` go to workers with mutable type "
                    f"`{judge.describe(item)}`"
                )
                found.append(ctx.diagnostic(PAR002, iterable, with_reason(what, reason)))
                break
    return tuple(found)


class Handoff(Enum):
    """How a call hands a function to another thread or process."""

    PARALLEL = "parallel"
    """Started to run alongside the caller (`Thread`, `submit`, `map`): it must be pure."""
    OFF_THE_LOOP = "off the loop"
    """`asyncio.to_thread` or `loop.run_in_executor`: how an async function waits on
    blocking I/O without stalling the event loop (AIO001). It may do I/O, but the loop goes
    on meanwhile, so it must not change shared state."""


@final
@dataclass(frozen=True, slots=True)
class WorkerCall:
    """A function expression a call hands to a worker, and how."""

    function: ast.expr
    handoff: Handoff


def _worker_call(call: ast.Call, ctx: FileContext, view: SemanticView) -> WorkerCall | None:
    """The function a call hands to a worker, if this call starts one."""
    match call.func:
        case ast.Attribute(value=receiver, attr=method) if (
            method in SUBMIT_METHODS | MAP_METHODS and _is_executor(view.type_of(receiver), view)
        ):
            function = call.args[0] if call.args else None
            handoff = Handoff.PARALLEL
        case ast.Attribute(attr="run_in_executor"):
            function = call.args[1] if len(call.args) > 1 else None
            handoff = Handoff.OFF_THE_LOOP
        case func if ctx.qualified_name(func) == "asyncio.to_thread":
            function = call.args[0] if call.args else None
            handoff = Handoff.OFF_THE_LOOP
        case func if ctx.qualified_name(func) in WORKER_CONSTRUCTORS:
            targets = tuple(k.value for k in call.keywords if k.arg == "target")
            function = targets[0] if targets else None
            handoff = Handoff.PARALLEL
        case _:
            return None
    return None if function is None else WorkerCall(function, handoff)


def _check_worker_function(
    node: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    worker = _worker_call(node, ctx, view)
    callee = None if worker is None else view.definition_of(worker.function)
    if worker is None or callee is None:
        return ()
    site = CallSite(callee, ast.unparse(worker.function), ctx.span(worker.function))
    problem = _worker_problem(worker, site, purity) or _changed_receiver(worker, site, purity, view)
    if problem is None:
        return ()
    return (ctx.diagnostic(PAR001, worker.function, f"`{site.shown}` {problem}"),)


def _worker_problem(worker: WorkerCall, site: CallSite, purity: PurityTable) -> str | None:
    """Why the work itself is not safe to hand over this way, if it isn't."""
    match worker.handoff:
        case Handoff.PARALLEL:
            # Logging is thread-safe and ambient: a worker that only logs shares nothing.
            ambient = purity.with_ambient
            if not is_impure(ambient.of_call(site)):
                return None
            return f"runs on a worker and is impure: {ambient.explain(site)}"
        case Handoff.OFF_THE_LOOP:
            path = None if site.callee is None else purity.sharing.get(site.callee)
            if path is None:
                return None
            what = "runs in a thread while the event loop goes on, and changes shared state"
            return f"{what}: {path.shown()}"


def _changed_receiver(
    worker: WorkerCall, site: CallSite, purity: PurityTable, view: SemanticView
) -> str | None:
    """A bound method that changes its own object (`pool.submit(counter.add)`): that object
    is still in the caller's hands. Not an effect of the method itself, so purity misses it."""
    match worker.function:
        case ast.Attribute(value=receiver) if site.callee in purity.changing and not isinstance(
            view.type_of(receiver), TypeObjT
        ):
            return (
                f"runs on a worker and changes its own object, `{ast.unparse(receiver)}`, "
                "which the caller can still reach"
            )
        case _:
            return None


def _check_shared_object(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """A lock, event or queue made in a function that keeps it to itself."""
    t = view.type_of(node)
    if t is None or not view.judge.is_shared(t) or as_class_object(view.type_of(node.func)) is None:
        return ()  # not made here: `hub.next_signal()` returns one the hub shares
    shown = f"`{ast.unparse(node.func)}(...)`"
    parent = ctx.parent(node)
    match parent:
        case ast.withitem(optional_vars=None):
            what = f"{shown} makes a new object on each run, which no other code can hold"
            return (ctx.diagnostic(PAR003, node, what),)
        case (
            ast.withitem(optional_vars=ast.Name(id=name))
            | ast.Assign(targets=[ast.Name(id=name)])
            | ast.AnnAssign(target=ast.Name(id=name))
        ):
            function = ctx.enclosing_function(node)
            if function is None or not _kept_to_itself(name, function, ctx):
                return ()
            what = f"`{name}` is a new {shown} that never leaves this function"
            return (ctx.diagnostic(PAR003, node, what),)
        case _:
            return ()  # returned, stored, passed on: shared with someone


def _kept_to_itself(name: str, function: FunctionNode, ctx: FileContext) -> bool:
    """Local `name` is used, and every use keeps it in `function`: it is entered with
    `with`, or its methods are called. Passing it on, storing, returning or yielding it,
    or a nested function or lambda using it, shares it."""
    if any(
        isinstance(node, ast.Global | ast.Nonlocal) and name in node.names
        for node in ast.walk(function)
    ):
        return False
    uses = tuple(
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load)
    )
    return bool(uses) and all(_stays(use, function, ctx) for use in uses)


def _stays(use: ast.Name, function: FunctionNode, ctx: FileContext) -> bool:
    inner = itertools.takewhile(lambda a: a is not function, ctx.ancestors(use))
    if any(isinstance(a, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) for a in inner):
        return False  # captured by a nested function
    parent = ctx.parent(use)
    match parent:
        case ast.withitem(context_expr=expr) if expr is use:
            return True
        case ast.Attribute(value=value) if value is use:
            # `event.set()` keeps it here; `run(event.set)` hands the bound method on.
            call = ctx.parent(parent)
            return isinstance(call, ast.Call) and call.func is parent
        case _:
            return False


RULES: Final = (
    on_graph(PAR001, ast.Call, _check_worker_function),
    on_typed(PAR002, ast.Call, _check_worker_arguments),
    on_typed(PAR003, ast.Call, _check_shared_object),
)
