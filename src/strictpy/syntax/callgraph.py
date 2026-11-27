"""Build call-graph nodes from a typed file. Core.

Each module-level function and method becomes a `FunctionNode`. Nested functions and
lambdas are folded into the function that defines them: their effects and calls count
as the outer function's, and calls to them are not edges.
"""

import ast
from typing import Final

from strictpy.semantic.facts import (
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
)
from strictpy.semantic.purity import CallSite, Effect, FunctionNode
from strictpy.semantic.view import SemanticView
from strictpy.syntax.context import FileContext
from strictpy.syntax.patterns import parameters
from strictpy.syntax.rules.eff import EFFECTFUL_CALLS, caller_owned, parameter_mutation

type Function = ast.FunctionDef | ast.AsyncFunctionDef

_SCOPES: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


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
    return tuple(found)


def call_site(
    call: ast.Call, local: frozenset[str], ctx: FileContext, view: SemanticView
) -> CallSite | None:
    """The graph edge for a call, or None when the call is not an edge.

    Calls to parameters, local functions, and Callable-typed values are higher-order: the
    function itself doesn't decide what runs. Building a value class is always pure.
    """
    func = call.func
    shown = ast.unparse(func)
    span = ctx.span(call)
    if isinstance(func, ast.Name) and func.id in local:
        return None
    definition = view.definition_of(func)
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


def local_names(func: Function) -> frozenset[str]:
    """Parameters and nested functions anywhere inside `func`: calling them is not an edge."""
    names: set[str] = set()
    for node in ast.walk(func):
        match node:
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name) if node is not func:
                names.add(name)
            case ast.Assign(targets=[ast.Name(id=name)], value=ast.Lambda()):
                names.add(name)
            case _:
                pass
        if isinstance(node, _SCOPES):
            names.update(param.arg for param in parameters(node))
    return frozenset(names)


def _node(func: Function, fullname: str, ctx: FileContext, view: SemanticView) -> FunctionNode:
    local = local_names(func)
    owned = caller_owned(func, ctx)
    effects: list[Effect] = []
    calls: list[CallSite] = []
    if isinstance(func, ast.AsyncFunctionDef):
        effects.append(Effect("is `async`", ctx.span(func)))
    for node in ast.walk(func):
        match node:
            case ast.Global() | ast.Nonlocal():
                keyword = "global" if isinstance(node, ast.Global) else "nonlocal"
                effects.append(Effect(f"uses `{keyword}`", ctx.span(node)))
            case ast.Await():
                effects.append(Effect("awaits", ctx.span(node)))
            case ast.Call(func=callee) if ctx.qualified_name(callee) in EFFECTFUL_CALLS:
                shown = str(ctx.qualified_name(callee)).removeprefix("builtins.")
                effects.append(Effect(f"calls `{shown}()`", ctx.span(node)))
            case ast.Call():
                site = call_site(node, local, ctx, view)
                if site is not None:
                    calls.append(site)
            case _:
                pass
        mutation = parameter_mutation(node, owned, ctx) if owned else None
        if mutation is not None:
            effects.append(Effect(f"{mutation}, mutating a parameter", ctx.span(node)))
    return FunctionNode(fullname, ctx.span(func), tuple(effects), tuple(calls))
