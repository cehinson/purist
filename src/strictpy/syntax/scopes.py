"""What a function's names refer to, worked out once per function. Core.

Rules and the call graph ask the same questions about a function many times (which names
are its own, whose object a call runs on, which of its nodes run when it runs). Each answer
needs a walk over the function's body, so `FunctionScope` holds them all, built once.
"""

import ast
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, final

from strictpy.semantic.purity import Receiver

type Function = ast.FunctionDef | ast.AsyncFunctionDef

SCOPES: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def parameters(func: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> tuple[ast.arg, ...]:
    """All parameters of a function, in order."""
    args = func.args
    return (
        *args.posonlyargs,
        *args.args,
        *((args.vararg,) if args.vararg else ()),
        *args.kwonlyargs,
        *((args.kwarg,) if args.kwarg else ()),
    )


def root_names(expr: ast.expr) -> frozenset[str]:
    """Names that `expr` may alias: `a`, `a.b`, `a[1:]`, and containers of them."""
    match expr:
        case ast.Name(id=name):
            return frozenset({name})
        case ast.Attribute(value=value) | ast.Subscript(value=value):
            return root_names(value)
        case ast.Tuple(elts=elements) | ast.List(elts=elements) | ast.Set(elts=elements):
            return union(root_names(element) for element in elements)
        case ast.Dict(values=values):
            return union(root_names(value) for value in values)
        case ast.IfExp(body=body, orelse=orelse):
            return root_names(body) | root_names(orelse)
        case ast.BoolOp(values=values):
            return union(root_names(value) for value in values)
        case ast.NamedExpr(value=value):
            return root_names(value)
        case _:
            return frozenset()


def union(parts: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset[str]().union(*parts)


@final
@dataclass(frozen=True, slots=True)
class Owners:
    """Who owns the objects a function's names refer to."""

    own: frozenset[str]
    """Assigned in the function: values it made (or a parameter it rebound)."""
    self_name: str | None
    """`self`, for a method on an instance."""
    cls_name: str | None
    """`cls`, for a classmethod: the class is shared."""
    parameters: frozenset[str]

    def receiver(self, expr: ast.expr) -> Receiver | None:
        """Whose object `expr` is, by the name it starts from (`self.items[0]` is self's)."""
        roots = root_names(expr)
        if not roots or roots <= self.own:
            return None  # made here, or an expression strictpy can't trace
        if self.self_name in roots:
            return Receiver.SELF
        if self.cls_name in roots:
            return Receiver.SHARED
        if roots & self.parameters:
            return Receiver.PARAMETER
        return Receiver.SHARED


@final
@dataclass(frozen=True, slots=True)
class FunctionScope:
    """One function's names and the nodes that run with it."""

    local: frozenset[str]
    """Parameters and nested functions anywhere inside: calling them is not an edge."""
    owners: Owners
    executed: tuple[ast.AST, ...]
    """The nodes whose effects count as the function's own (`executed_nodes`)."""
    calls: tuple[ast.Call, ...]
    """Every call inside, in source order."""

    def same_calls(self, call: ast.Call) -> tuple[ast.Call, ...]:
        """The calls in this function to the same callee as written (`tokens.read`), in
        source order, `call` among them. Asked only about calls a rule reports."""
        shown = ast.unparse(call.func)
        same = tuple(
            c
            for c in self.calls
            if type(c.func) is type(call.func) and ast.unparse(c.func) == shown
        )
        return same if call in same else (call,)


def function_scope(func: Function, *, is_method: bool, on_instance: bool) -> FunctionScope:
    """Work out `func`'s scope. `is_method`: defined in a class, not a staticmethod;
    `on_instance`: also not a classmethod, so its first parameter is `self`."""
    params = tuple(p.arg for p in parameters(func))
    first = params[0] if is_method and params else None
    nodes = tuple(ast.walk(func))
    # A nested function's body counts as its outer function's, so its parameters are
    # objects given to the function too.
    nested = (
        p.arg
        for node in nodes
        if isinstance(node, SCOPES) and node is not func
        for p in parameters(node)
    )
    owners = Owners(
        own=_own_names(nodes),
        self_name=first if on_instance else None,
        cls_name=None if on_instance else first,
        parameters=frozenset((*params, *nested)),
    )
    return FunctionScope(
        local=_local_names(func, nodes),
        owners=owners,
        executed=_executed_nodes(func, nodes),
        calls=_calls(nodes),
    )


def _local_names(func: Function, nodes: tuple[ast.AST, ...]) -> frozenset[str]:
    names: set[str] = set()
    for node in nodes:
        match node:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) if node is not func:
                names.add(name)
            case ast.Assign(targets=[ast.Name(id=name)], value=ast.Lambda()):
                names.add(name)
            case _:
                pass
        if isinstance(node, SCOPES):
            names.update(param.arg for param in parameters(node))
    return frozenset(names)


def _executed_nodes(func: Function, nodes: tuple[ast.AST, ...]) -> tuple[ast.AST, ...]:
    """The nodes of `func` whose effects count as its own.

    A nested function that `func` only defines and returns, or never refers to (a factory,
    a decorator's wrapper, a handler registered by a decorator), doesn't run when `func`
    runs, so its body is left out; its decorators and defaults still run. A nested function
    that is called, passed on, or stored might run, so its body counts.
    """
    deferred = _deferred_functions(func, nodes)
    if not deferred:
        return nodes
    found: list[ast.AST] = [func]
    for node in found:  # breadth first, in `ast.walk` order; `found` grows as it goes
        if node in deferred and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found.extend((*node.decorator_list, node.args))
        else:
            found.extend(ast.iter_child_nodes(node))
    return tuple(found)


def _deferred_functions(func: Function, nodes: tuple[ast.AST, ...]) -> frozenset[ast.AST]:
    """Nested `def`s inside `func` whose name is used only as `return name`, if at all."""
    nested = tuple(
        node
        for node in nodes
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node is not func
    )
    if not nested:
        return frozenset()
    returned = frozenset(
        node.value
        for node in nodes
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Name)
    )
    used = frozenset(
        node.id
        for node in nodes
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node not in returned
    )
    return frozenset(def_ for def_ in nested if def_.name not in used)


def _own_names(nodes: tuple[ast.AST, ...]) -> frozenset[str]:
    """Names that hold values the function made itself: those assigned in it, including
    `except E as name` and names a `match` pattern binds. A parameter is one of them only
    once rebound (`xs = list(xs)`)."""
    found: set[str] = set()
    for node in nodes:
        match node:
            case ast.Name(id=name, ctx=ast.Store()):
                found.add(name)
            case ast.ExceptHandler(name=str(name)) | ast.MatchAs(name=str(name)):
                found.add(name)
            case ast.MatchStar(name=str(name)) | ast.MatchMapping(rest=str(name)):
                found.add(name)
            case _:
                pass
    return frozenset(found)


def _calls(nodes: tuple[ast.AST, ...]) -> tuple[ast.Call, ...]:
    return tuple(
        sorted(
            (node for node in nodes if isinstance(node, ast.Call)),
            key=lambda call: (call.lineno, call.col_offset),
        )
    )
