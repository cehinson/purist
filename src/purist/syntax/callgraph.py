"""Build call-graph nodes from a typed file. Core.

Each module-level function and method becomes a `FunctionNode`. Nested functions and
lambdas are folded into the function that defines them: their effects and calls count
as the outer function's, and calls to them are not edges. A nested function that is only
defined and returned (a factory or a decorator's wrapper) is not folded: it doesn't run
when the outer function does.

Decorators change what a call runs. A decorated function calls each decorator's wrapper
(`retry.<wrapper>`, see `WRAPPER`), and what a project function returns gets a node of its
own, so a function decorated with `@retry` does what `retry`'s wrapper does. The decorator
expressions themselves run where the function is defined, not when it is called.
"""

import ast
import dataclasses
from collections.abc import Iterator
from typing import Final

from purist.semantic.facts import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeVarT,
    UnionT,
    UnknownT,
    as_class_object,
)
from purist.semantic.ownership import Held, Owner, Parameter, Result, is_call_result
from purist.semantic.purity import (
    WRAPPER,
    CallSite,
    Effect,
    FunctionNode,
    Receiver,
    ResultChange,
    changes_parameter,
    receiver_for,
)
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext
from purist.syntax.effects import (
    BLOCKING_CALLS,
    CALL_EFFECTS,
    EFFECTFUL_CALLS,
    IO_CALLS,
    MUTATING_METHODS,
    parameter_mutation,
)
from purist.syntax.effects import Effect as CallEffect
from purist.syntax.ownership import Ownership
from purist.syntax.scopes import parameters

type Function = ast.FunctionDef | ast.AsyncFunctionDef

SUPER: Final = "builtins.super"
CACHE_WRAPPER: Final = "functools._lru_cache_wrapper"
"""The type of a `functools.cache` or `lru_cache` function: calling it runs the function."""
TRANSPARENT_DECORATORS: Final = frozenset(
    {
        "abc.abstractmethod",
        "builtins.classmethod",
        "builtins.property",
        "builtins.staticmethod",
        "contextlib.asynccontextmanager",
        "contextlib.contextmanager",
        "functools._SingleDispatchCallable.register",
        "functools.cache",
        "functools.cached_property",
        "functools.lru_cache",
        "functools.singledispatch",
        "functools.singledispatchmethod",
        "functools.singledispatchmethod.register",
        "functools.wraps",
        *(
            f"{module}.{name}"
            for module in ("typing", "typing_extensions")
            for name in ("final", "no_type_check", "overload", "override")
        ),
    }
)
"""Decorators that leave what a call runs as it is: they cache it, make it a method or a
property, or only tell the type checker something."""
PROPERTY_PARTS: Final = frozenset({"getter", "setter", "deleter"})
"""`@name.setter` on a property: the type checker records nothing for it."""


def function_fullname(func: Function, ctx: FileContext) -> str | None:
    """`module.Class.method` or `module.function`; None for functions nested in functions."""
    names = [func.name]
    for ancestor in ctx.ancestors(func):
        match ancestor:
            case ast.ClassDef(name=name):
                names.append(name)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.Lambda():
                return None
            case _:
                pass
    return ".".join((ctx.module, *reversed(names)))


def function_nodes(ctx: FileContext) -> tuple[FunctionNode, ...]:
    """Call-graph nodes for every function in a file that has types."""
    view = ctx.semantic
    if view is None:
        return ()
    found: list[FunctionNode] = []
    for node in ast.walk(ctx.tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        fullname = function_fullname(node, ctx)
        if fullname is not None:
            found.append(_node(node, fullname, ctx, view))
            found.extend(_wrapper_nodes(node, fullname, ctx, view))
    return tuple(found)


def decorator_sites(func: Function, ctx: FileContext, view: SemanticView) -> tuple[CallSite, ...]:
    """What else runs when `func` is called: for each decorator, the wrapper it puts around
    `func`. `@retry` gives `retry.<wrapper>`; `@retry(times=3)` gives
    `retry.<wrapper>.<wrapper>`, since `retry(times=3)` returns the decorator. Whether the
    wrapper exists is settled once the whole graph is known (`unwrap`)."""
    return tuple(
        site
        for decorator in func.decorator_list
        if (site := decorator_site(decorator, ctx, view)) is not None
    )


def decorator_site(decorator: ast.expr, ctx: FileContext, view: SemanticView) -> CallSite | None:
    target, depth = (decorator.func, 2) if isinstance(decorator, ast.Call) else (decorator, 1)
    definition = view.definition_of(target)
    named = (ctx.qualified_name(target), definition)
    if any(name in TRANSPARENT_DECORATORS for name in named):
        return None
    if isinstance(target, ast.Attribute) and target.attr in PROPERTY_PARTS and definition is None:
        return None
    shown = f"@{ast.unparse(target)}"
    span = ctx.span(decorator)
    if definition is not None:
        return CallSite(".".join((definition, *(WRAPPER,) * depth)), shown, span)
    match view.type_of(target):
        case TypeObjT(fullname=name):
            # `@Retry`: calls run `Retry.__call__`; `@Retry(3)`: they run what it returns.
            callee = ".".join((f"{name}.__call__", *(WRAPPER,) * (depth - 1)))
            return CallSite(callee, shown, span)
        case (
            NamedT()
            | TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return CallSite(None, shown, span)


def _wrapper_nodes(
    func: Function, fullname: str, ctx: FileContext, view: SemanticView
) -> tuple[FunctionNode, ...]:
    """Nodes for what `func` returns, if it is a decorator: `retry.<wrapper>` for the
    functions it defines and returns, and `retry.<wrapper>.<wrapper>` for what those
    return in turn. Calls to the function being decorated, a parameter of an outer level,
    are not edges: that function is the decorated one's own node."""
    found: list[FunctionNode] = []
    level: tuple[Function, ...] = (func,)
    given = frozenset(p.arg for p in parameters(func))
    name = fullname
    for _ in range(2):
        level = tuple(inner for outer in level for inner in _returned_functions(outer))
        if not level:
            break
        name = f"{name}.{WRAPPER}"
        parts = tuple(_node(inner, name, ctx, view) for inner in level)
        found.append(
            FunctionNode(
                name,
                parts[0].span,
                tuple(effect for part in parts for effect in part.effects),
                tuple(call for part in parts for call in part.calls if call.shown not in given),
                is_async=any(part.is_async for part in parts),
                raises=any(part.raises for part in parts),
            )
        )
        given |= frozenset(p.arg for inner in level for p in parameters(inner))
    return tuple(found)


def _returned_functions(func: Function) -> tuple[Function, ...]:
    """The functions `func` defines in its own body and returns by name."""
    own = tuple(_own_nodes(func))
    returned = frozenset(
        node.value.id
        for node in own
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Name)
    )
    return tuple(
        node
        for node in own
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in returned
    )


def _own_nodes(func: Function) -> Iterator[ast.AST]:
    """The nodes in `func`'s body, with nested functions and classes but not their bodies."""
    pending: list[ast.AST] = list(func.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            pending.extend(ast.iter_child_nodes(node))


def call_site(
    call: ast.Call, local: frozenset[str], ctx: FileContext, view: SemanticView
) -> CallSite | None:
    """The graph edge for a call, or None when the call is not an edge.

    Calls to parameters, local functions, and Callable-typed values are higher-order: the
    function itself doesn't decide what runs. Building a value class is always pure, and
    so is `super()`, which only finds the next class: the method called on it is the edge.
    """
    func = call.func
    shown = ast.unparse(func)
    span = ctx.span(call)
    if isinstance(func, ast.Name) and (func.id in local or ctx.qualified_name(func) == SUPER):
        return None
    definition = view.definition_of(func)
    if definition is not None and "__mypy-" in definition:
        return None  # generated by a mypy plugin, e.g. dataclasses.replace
    if definition is not None:
        return CallSite(definition, shown, span)
    match view.type_of(func):
        case TypeObjT(fullname=name):
            facts = view.class_facts(name)
            if facts is not None and (facts.is_value or facts.frozen_record is not None):
                return None
            return CallSite(f"{name}.__init__", shown, span)
        case CallableT():
            return None
        case NamedT(fullname=name) if name == CACHE_WRAPPER:
            cached = _cached_function(func, ctx)
            return CallSite(cached, shown, span)
        case (
            NamedT()
            | TupleT()
            | UnionT()
            | LiteralT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return CallSite(None, shown, span)


def _cached_function(func: ast.expr, ctx: FileContext) -> str | None:
    """The function a `functools.cache` call runs: one defined at the top of this module, or
    imported. mypy records the cache's type for the call, not the function."""
    match func:
        case ast.Name(id=name) if name not in ctx.imports:
            defined = any(
                isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) and stmt.name == name
                for stmt in ctx.tree.body
            )
            return f"{ctx.module}.{name}" if defined else None
        case _:
            return ctx.qualified_name(func)


def receiver_of(
    call: ast.Call, func: Function, ctx: FileContext, view: SemanticView
) -> Owner | None:
    """The owner of the object a method call in `func` runs on (`CallSite.receiver`).
    Through the class (`Base.__init__(self, message)`), it is the first argument's."""
    return _receiver(call, ctx.scope(func).ownership, view)


def _receiver(call: ast.Call, ownership: Ownership, view: SemanticView) -> Owner | None:
    if not isinstance(call.func, ast.Attribute):
        return None
    target = call.func.value
    if as_class_object(view.type_of(target)) is not None:
        if not call.args:
            return None  # a class or static method: it gets no object to change
        target = call.args[0]
    return ownership.of(target)


def _node(func: Function, fullname: str, ctx: FileContext, view: SemanticView) -> FunctionNode:
    scope = ctx.scope(func)
    local = scope.local
    ownership = scope.ownership
    effects: list[Effect] = []
    calls: list[CallSite] = []
    results: list[ResultChange] = []
    changes_self = False
    if isinstance(func, ast.AsyncFunctionDef):
        effects.append(Effect("is `async`", ctx.span(func)))
    decorating = frozenset(node for d in func.decorator_list for node in ast.walk(d))
    executed = tuple(node for node in scope.executed if node not in decorating)
    calls.extend(decorator_sites(func, ctx, view))
    for node in executed:
        changed = _changed_object(node, view)
        owner = None if changed is None else ownership.of(changed)
        whose = None if owner is None else receiver_for(owner)
        changes_self = changes_self or whose is Receiver.SELF
        if changed is not None and whose is Receiver.SHARED:
            what = f"changes `{ast.unparse(changed)}`, which outlives the call"
            effects.append(Effect(what, ctx.span(node), shares=True))
        if changed is not None and is_call_result(owner):
            results.append(ResultChange(owner, f"changes `{ast.unparse(changed)}`", ctx.span(node)))
        # A parameter's changes are `parameter_mutation`'s, below.
        match node:
            case ast.Global() | ast.Nonlocal():
                keyword = "global" if isinstance(node, ast.Global) else "nonlocal"
                effects.append(Effect(f"uses `{keyword}`", ctx.span(node), shares=True))
            case ast.Await():
                effects.append(Effect("awaits", ctx.span(node)))
            case ast.Call(func=callee) if (name := ctx.qualified_name(callee)) in EFFECTFUL_CALLS:
                shown = str(name).removeprefix("builtins.")
                effect = Effect(
                    f"calls `{shown}()`",
                    ctx.span(node),
                    is_io=name in IO_CALLS,
                    blocks=name in BLOCKING_CALLS,
                    outputs=CALL_EFFECTS[name] is CallEffect.OUTPUT,
                )
                effects.append(effect)
            case ast.Call():
                site = call_site(node, local, ctx, view)
                if site is not None:
                    calls.append(_with_receiver(site, _receiver(node, ownership, view)))
            case _:
                pass
        mutation = parameter_mutation(node, lambda e: changes_parameter(ownership.of(e)), view)
        if mutation is not None:
            effects.append(Effect(f"{mutation}, mutating a parameter", ctx.span(node)))
    return FunctionNode(
        fullname,
        ctx.span(func),
        tuple(effects),
        tuple(calls),
        is_instance_method=ctx.on_instance(func),
        is_async=isinstance(func, ast.AsyncFunctionDef),
        raises=_raises(executed),
        changes_self=changes_self,
        returns=ownership.returns,
        result_changes=tuple(results),
        cleans_up=isinstance(func, ast.AsyncFunctionDef) and _cleans_up_after_yield(func),
    )


def _cleans_up_after_yield(func: Function) -> bool:
    """A `yield` inside `with`, `async with`, or the body of a `try` with a `finally`."""
    own = tuple(_own_nodes(func))
    return any(
        isinstance(inner, ast.Yield)
        for node in own
        if isinstance(node, ast.With | ast.AsyncWith)
        or (isinstance(node, ast.Try | ast.TryStar) and node.finalbody)
        for stmt in node.body
        for inner in ast.walk(stmt)
    )


def _with_receiver(site: CallSite, owner: Owner | None) -> CallSite:
    if owner is None:
        return dataclasses.replace(site, receiver=None)
    match owner.base:
        case Result():
            return dataclasses.replace(site, result_receiver=owner)
        case Held() | Parameter():
            return dataclasses.replace(site, receiver=receiver_for(owner))


def _changed_object(node: ast.AST, view: SemanticView) -> ast.expr | None:
    """The object a statement changes in place: `x` in `x.a = 1`, `x[k] = v`, `del x[k]`,
    or `x.append(v)` on a mutable container. Rebinding a name changes no object."""
    match node:
        case (
            ast.Attribute(value=value, ctx=ast.Store() | ast.Del())
            | ast.Subscript(value=value, ctx=ast.Store() | ast.Del())
        ):
            return value
        case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if (
            method in MUTATING_METHODS
        ):
            t = view.type_of(receiver)
            return receiver if t is not None and view.judge.is_mutable_container(t) else None
        case _:
            return None


def _raises(nodes: tuple[ast.AST, ...]) -> bool:
    """Raises or asserts: a check (`FunctionNode.raises`)."""
    return any(isinstance(node, ast.Raise | ast.Assert) for node in nodes)
