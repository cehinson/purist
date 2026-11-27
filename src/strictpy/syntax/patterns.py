"""Shared expression patterns used by several rules. Core."""

import ast
from collections.abc import Iterable
from typing import Final

from strictpy.syntax.context import FileContext

MUTABLE_FACTORIES: Final = frozenset(
    {
        "array.array",
        "builtins.bytearray",
        "builtins.dict",
        "builtins.dict.fromkeys",
        "builtins.list",
        "builtins.set",
        "builtins.sorted",
        "collections.ChainMap",
        "collections.Counter",
        "collections.OrderedDict",
        "collections.defaultdict",
        "collections.deque",
    }
)


def is_fresh_mutable(expr: ast.expr, ctx: FileContext) -> bool:
    """True if `expr` builds a new mutable value, directly or nested in a tuple."""
    match expr:
        case (
            ast.List()
            | ast.Dict()
            | ast.Set()
            | ast.ListComp()
            | ast.DictComp()
            | ast.SetComp()
            | ast.GeneratorExp()
        ):
            return True
        case ast.Call(func=func):
            return ctx.qualified_name(func) in MUTABLE_FACTORIES
        case ast.Tuple(elts=elements):
            return any(is_fresh_mutable(element, ctx) for element in elements)
        case ast.IfExp(body=body, orelse=orelse):
            return is_fresh_mutable(body, ctx) or is_fresh_mutable(orelse, ctx)
        case ast.BoolOp(values=values):
            return any(is_fresh_mutable(value, ctx) for value in values)
        case ast.NamedExpr(value=value):
            return is_fresh_mutable(value, ctx)
        case _:
            return False


def direct_names(expr: ast.expr) -> frozenset[str]:
    """Names whose objects become part of the value of `expr` as-is (not copied)."""
    match expr:
        case ast.Name(id=name):
            return frozenset({name})
        case ast.Tuple(elts=elements) | ast.List(elts=elements) | ast.Set(elts=elements):
            return _union(direct_names(element) for element in elements)
        case ast.Dict(keys=keys, values=values):
            parts = (*(key for key in keys if key is not None), *values)
            return _union(direct_names(part) for part in parts)
        case ast.IfExp(body=body, orelse=orelse):
            return direct_names(body) | direct_names(orelse)
        case ast.BoolOp(values=values):
            return _union(direct_names(value) for value in values)
        case ast.NamedExpr(value=value):
            return direct_names(value)
        case _:
            return frozenset()


def root_names(expr: ast.expr) -> frozenset[str]:
    """Names that `expr` may alias: `a`, `a.b`, `a[1:]`, and containers of them."""
    match expr:
        case ast.Name(id=name):
            return frozenset({name})
        case ast.Attribute(value=value) | ast.Subscript(value=value):
            return root_names(value)
        case ast.Tuple(elts=elements) | ast.List(elts=elements) | ast.Set(elts=elements):
            return _union(root_names(element) for element in elements)
        case ast.Dict(values=values):
            return _union(root_names(value) for value in values)
        case ast.IfExp(body=body, orelse=orelse):
            return root_names(body) | root_names(orelse)
        case ast.BoolOp(values=values):
            return _union(root_names(value) for value in values)
        case ast.NamedExpr(value=value):
            return root_names(value)
        case _:
            return frozenset()


def is_copy_of(expr: ast.expr, names: frozenset[str]) -> bool:
    """True for `x.copy()` where `x` is one of `names`."""
    match expr:
        case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr="copy"), args=[]):
            return name in names
        case _:
            return False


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


def _union(parts: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset[str]().union(*parts)
