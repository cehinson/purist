"""Flow-sensitive tracking of "tainted" local names through one function body. Core.

A `Tracker` says which assignments taint a name and which returned, yielded, or stored
values are a problem. The walk follows statements in order, merges branches, and runs loop
bodies twice so that taint created late in a loop reaches its start. Nested functions and
classes are separate scopes and are not entered.
"""

import ast
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import final

type State = frozenset[str]
type Predicate = Callable[[ast.expr, State], bool]


@final
@dataclass(frozen=True, slots=True)
class Tracker:
    """What taints a name, and what counts as a leak."""

    taints: Predicate
    """Assigning this value makes the target name tainted."""
    iter_taints: Predicate
    """Looping over this value makes the loop variable tainted."""
    sink: Predicate
    """Returning or yielding this value is a finding."""
    store_sink: Predicate | None
    """Storing this value into an attribute or item is a finding (None: never)."""


@final
@dataclass(frozen=True, slots=True)
class Finding:
    """A returned, yielded, or stored value that leaks taint."""

    node: ast.AST
    """The `return`, `yield`, or store target."""
    value: ast.expr
    state: State
    """Tainted names at that point."""


def analyze(body: Iterable[ast.stmt], initial: State, tracker: Tracker) -> tuple[Finding, ...]:
    """All findings in a function body, one per node."""
    _, findings = _block(body, initial, tracker)
    unique = {id(finding.node): finding for finding in findings}
    return tuple(unique.values())


def _block(
    stmts: Iterable[ast.stmt], state: State, tracker: Tracker
) -> tuple[State, tuple[Finding, ...]]:
    findings: list[Finding] = []
    current = state
    for stmt in stmts:
        current, found = _stmt(stmt, current, tracker)
        findings.extend(found)
    return current, tuple(findings)


def _stmt(stmt: ast.stmt, state: State, tracker: Tracker) -> tuple[State, tuple[Finding, ...]]:
    match stmt:
        case ast.Assign(targets=targets, value=value):
            found = (*_yields(stmt, state, tracker), *_stores(targets, value, state, tracker))
            return _bind_all(targets, value, state, tracker), found
        case ast.AnnAssign(target=target, value=ast.expr() as value):
            found = (*_yields(stmt, state, tracker), *_stores((target,), value, state, tracker))
            return _bind(target, value, state, tracker), found
        case ast.Return(value=ast.expr() as value):
            leak = (Finding(stmt, value, state),) if tracker.sink(value, state) else ()
            return state, (*_yields(stmt, state, tracker), *leak)
        case ast.If(body=body, orelse=orelse):
            return _branches((body, orelse), state, tracker)
        case (
            ast.For(target=target, iter=iterable, body=body, orelse=orelse)
            | ast.AsyncFor(target=target, iter=iterable, body=body, orelse=orelse)
        ):
            return _loop(body, orelse, state, tracker, (target, iterable))
        case ast.While(body=body, orelse=orelse):
            return _loop(body, orelse, state, tracker, None)
        case ast.With(items=items, body=body) | ast.AsyncWith(items=items, body=body):
            bound = names_in(tuple(item.optional_vars for item in items if item.optional_vars))
            return _block(body, state - bound, tracker)
        case ast.Try() | ast.TryStar():
            return _try(stmt, state, tracker)
        case ast.Match(cases=cases):
            arms = tuple(
                _block(case.body, state - names_in((case.pattern,)), tracker) for case in cases
            )
            return _merge(state, arms)
        case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name):
            return state - {name}, ()
        case ast.Delete(targets=targets):
            return state - names_in(targets), ()
        case _:
            return state, _yields(stmt, state, tracker)


def _branches(
    blocks: tuple[Sequence[ast.stmt], ...], state: State, tracker: Tracker
) -> tuple[State, tuple[Finding, ...]]:
    arms = tuple(_block(block, state, tracker) for block in blocks)
    states = tuple(arm_state for arm_state, _ in arms)
    return frozenset[str]().union(*states), tuple(f for _, found in arms for f in found)


def _merge(
    state: State, arms: tuple[tuple[State, tuple[Finding, ...]], ...]
) -> tuple[State, tuple[Finding, ...]]:
    states = tuple(arm_state for arm_state, _ in arms)
    return state.union(*states), tuple(f for _, found in arms for f in found)


def _loop(
    body: Sequence[ast.stmt],
    orelse: Sequence[ast.stmt],
    state: State,
    tracker: Tracker,
    header: tuple[ast.expr, ast.expr] | None,
) -> tuple[State, tuple[Finding, ...]]:
    first, _ = _block(body, _enter_loop(header, state, tracker), tracker)
    second, found = _block(body, _enter_loop(header, state | first, tracker), tracker)
    after, found_else = _block(orelse, state | second, tracker)
    return state | second | after, (*found, *found_else)


def _enter_loop(header: tuple[ast.expr, ast.expr] | None, state: State, tracker: Tracker) -> State:
    if header is None:
        return state
    target, iterable = header
    bound = names_in((target,))
    return state | bound if tracker.iter_taints(iterable, state) else state - bound


def _try(
    stmt: ast.Try | ast.TryStar, state: State, tracker: Tracker
) -> tuple[State, tuple[Finding, ...]]:
    after_body, found_body = _block(stmt.body, state, tracker)
    handlers = tuple(
        _block(
            handler.body,
            (state | after_body) - frozenset({handler.name} if handler.name else ()),
            tracker,
        )
        for handler in stmt.handlers
    )
    after_else, found_else = _block(stmt.orelse, after_body, tracker)
    merged, found_handlers = _merge(after_else, handlers)
    after_final, found_final = _block(stmt.finalbody, merged, tracker)
    return after_final, (*found_body, *found_handlers, *found_else, *found_final)


def _bind_all(
    targets: Sequence[ast.expr], value: ast.expr, state: State, tracker: Tracker
) -> State:
    current = state
    for target in targets:
        current = _bind(target, value, current, tracker)
    return current


def _bind(target: ast.expr, value: ast.expr, state: State, tracker: Tracker) -> State:
    match target, value:
        case ast.Name(id=name), _:
            return state | {name} if tracker.taints(value, state) else state - {name}
        case (
            (ast.Tuple(elts=targets) | ast.List(elts=targets)),
            (ast.Tuple(elts=values) | ast.List(elts=values)),
        ) if len(targets) == len(values) and not _has_starred(values):
            current = state
            for sub_target, sub_value in zip(targets, values, strict=True):
                current = _bind(sub_target, sub_value, current, tracker)
            return current
        case ((ast.Tuple() | ast.List() | ast.Starred()), _):
            return state - names_in((target,))
        case _:
            return state


def _stores(
    targets: Iterable[ast.expr], value: ast.expr, state: State, tracker: Tracker
) -> tuple[Finding, ...]:
    sink = tracker.store_sink
    if sink is None or not sink(value, state):
        return ()
    return tuple(
        Finding(target, value, state)
        for target in targets
        if isinstance(target, ast.Attribute | ast.Subscript) and not (_root(target) & state)
    )


def _yields(stmt: ast.stmt, state: State, tracker: Tracker) -> tuple[Finding, ...]:
    return tuple(
        Finding(node, node.value, state)
        for node in _walk_expressions(stmt)
        if isinstance(node, ast.Yield)
        and node.value is not None
        and tracker.sink(node.value, state)
    )


def _walk_expressions(stmt: ast.stmt) -> tuple[ast.AST, ...]:
    """Nodes inside a simple statement, without entering lambdas."""
    found: list[ast.AST] = []
    pending: list[ast.AST] = list(ast.iter_child_nodes(stmt))
    while pending:
        node = pending.pop()
        found.append(node)
        if not isinstance(node, ast.Lambda):
            pending.extend(ast.iter_child_nodes(node))
    return tuple(found)


def _root(expr: ast.expr) -> frozenset[str]:
    match expr:
        case ast.Name(id=name):
            return frozenset({name})
        case ast.Attribute(value=value) | ast.Subscript(value=value):
            return _root(value)
        case _:
            return frozenset()


def _has_starred(values: Sequence[ast.expr]) -> bool:
    return any(isinstance(value, ast.Starred) for value in values)


def names_in(nodes: Iterable[ast.AST]) -> frozenset[str]:
    """Every name bound by targets or patterns (Name, MatchAs, MatchStar, MatchMapping rest)."""
    names: set[str] = set()
    for root in nodes:
        for node in ast.walk(root):
            match node:
                case ast.Name(id=name):
                    names.add(name)
                case ast.MatchAs(name=str() as name) | ast.MatchStar(name=str() as name):
                    names.add(name)
                case ast.MatchMapping(rest=str() as name):
                    names.add(name)
                case _:
                    pass
    return frozenset(names)
