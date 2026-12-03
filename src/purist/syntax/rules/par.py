"""PAR: work handed to threads and processes shares nothing mutable. Core."""

import ast
from dataclasses import dataclass
from enum import Enum
from typing import Final, final

from purist.config.model import Zone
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
    as_named,
)
from purist.semantic.properties import with_reason
from purist.semantic.purity import CallSite, PurityTable, is_impure
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on_graph, on_typed

EXECUTOR_BASES: Final = frozenset(
    {"concurrent.futures._base.Executor", "multiprocessing.pool.Pool"}
)
SUBMIT_METHODS: Final = frozenset({"submit", "apply", "apply_async"})
MAP_METHODS: Final = frozenset({"map", "map_async", "imap", "imap_unordered", "starmap"})
WORKER_CONSTRUCTORS: Final = frozenset({"threading.Thread", "multiprocessing.Process"})
SHARED_BY_DESIGN: Final = frozenset(
    {
        "_thread.LockType",
        "_thread.lock",
        "_thread.RLock",
        "threading.Barrier",
        "threading.Condition",
        "threading.Event",
        "threading.Semaphore",
        "queue.Queue",
        "queue.SimpleQueue",
        "_queue.SimpleQueue",
        "multiprocessing.queues.Queue",
        "multiprocessing.queues.SimpleQueue",
        "multiprocessing.synchronize.Barrier",
        "multiprocessing.synchronize.Condition",
        "multiprocessing.synchronize.Event",
        "multiprocessing.synchronize.SemLock",
        "asyncio.locks.Condition",
        "asyncio.locks.Event",
        "asyncio.locks.Lock",
        "asyncio.locks.Semaphore",
        "asyncio.queues.Queue",
    }
)
"""Synchronization primitives and queues: made to be shared between workers. Subclasses
(`BoundedSemaphore`, `PriorityQueue`) are covered."""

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


def _shared_by_design(t: TypeRef, view: SemanticView) -> bool:
    """A lock, event or queue (or one of them or `None`): sharing it is its purpose."""
    match t:
        case NamedT(fullname=name):
            facts = view.class_facts(name)
            ancestors = (name,) if facts is None else facts.ancestors
            return any(a in SHARED_BY_DESIGN for a in ancestors)
        case UnionT(members=members):
            return all(_shared_by_design(m, view) for m in members if not isinstance(m, NoneT))
        case (
            TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return False


def _check_worker_arguments(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    found: list[Diagnostic] = []
    for argument in (a for shared in _shared_arguments(node, ctx, view) for a in _unpack(shared)):
        t = view.type_of(argument)
        shared = t is not None and _shared_by_design(t, view)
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


RULES: Final = (
    on_graph(PAR001, ast.Call, _check_worker_function),
    on_typed(PAR002, ast.Call, _check_worker_arguments),
)
