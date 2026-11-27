"""IMM: immutability of classes and their attributes. Core."""

import ast
from typing import Final

from strictpy.config.model import ALL_ZONES, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.classes import classify, local_exception_names, record_decorator
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.index import Kind
from strictpy.syntax.patterns import is_fresh_mutable

CONSTRUCTION_METHODS: Final = frozenset(
    {"__init__", "__new__", "__post_init__", "__attrs_post_init__", "__setstate__"}
)

IMM001: Final = RuleMeta(
    id="IMM001",
    title="Core classes are values",
    zones=frozenset({Zone.CORE}),
    level=Level.SYNTAX,
    why="core holds data and decisions, not stateful objects.",
    fix="make it a frozen dataclass, NamedTuple, Enum, Protocol, or exception.",
)
IMM002: Final = RuleMeta(
    id="IMM002",
    title="Dataclasses and models are frozen",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a mutable record can change under anyone who holds it.",
    fix="use `@dataclass(frozen=True)` (attrs: `@frozen`; pydantic: `frozen=True`).",
)
IMM006: Final = RuleMeta(
    id="IMM006",
    title="Class attributes are immutable",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a mutable class attribute is state shared by every instance.",
    fix="use an immutable value: `tuple(...)`, `frozenset(...)`, or `MappingProxyType(...)`.",
)
IMM007: Final = RuleMeta(
    id="IMM007",
    title="object.__setattr__ only while constructing",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="setting attributes on a frozen object after construction breaks immutability.",
    fix="return a changed copy with `dataclasses.replace(...)`.",
)


def _check_core_class(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.ClassDef(name=name):
            kind = classify(node, ctx, local_exception_names(ctx.tree, ctx))
            if kind is Kind.PLAIN:
                return (ctx.diagnostic(IMM001, node, f"core class `{name}` is a plain class"),)
            return ()
        case _:
            return ()


def _check_frozen(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.ClassDef(name=name):
            if classify(node, ctx, frozenset()) is not Kind.MUTABLE_RECORD:
                return ()
            record = record_decorator(node, ctx)
            anchor = node if record is None else record[0]
            return (ctx.diagnostic(IMM002, anchor, f"`{name}` is not frozen"),)
        case _:
            return ()


def _check_class_attributes(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.ClassDef(name=class_name, body=body):
            return tuple(
                ctx.diagnostic(
                    IMM006, stmt, f"class attribute `{class_name}.{name}` is a mutable value"
                )
                for stmt in body
                for name, value in _class_assignments(stmt)
                if not (name.startswith("__") and name.endswith("__"))
                and is_fresh_mutable(value, ctx)
            )
        case _:
            return ()


def _class_assignments(stmt: ast.stmt) -> tuple[tuple[str, ast.expr], ...]:
    match stmt:
        case ast.Assign(targets=targets, value=value):
            return tuple((target.id, value) for target in targets if isinstance(target, ast.Name))
        case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
            return ((name, value),)
        case _:
            return ()


def _check_setattr(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    function = ctx.enclosing_function(node)
    if function is None or function.name in CONSTRUCTION_METHODS:
        return ()
    params = function.args.posonlyargs + function.args.args
    if not params:
        return ()
    receiver = params[0].arg
    match node:
        case ast.Call(
            func=ast.Attribute(attr="__setattr__", value=ast.Call(func=func, args=[]))
        ) if ctx.qualified_name(func) == "builtins.super":
            pass
        case ast.Call(func=ast.Attribute(attr="__setattr__", value=owner), args=[first, *_]) if (
            ctx.qualified_name(owner) == "builtins.object"
            and isinstance(first, ast.Name)
            and first.id == receiver
        ):
            pass
        case _:
            return ()
    what = f"`__setattr__` on `{receiver}` in `{function.name}`, outside construction"
    return (ctx.diagnostic(IMM007, node, what),)


RULES: Final = (
    SyntaxRule(meta=IMM001, node_types=(ast.ClassDef,), check=_check_core_class),
    SyntaxRule(meta=IMM002, node_types=(ast.ClassDef,), check=_check_frozen),
    SyntaxRule(meta=IMM006, node_types=(ast.ClassDef,), check=_check_class_attributes),
    SyntaxRule(meta=IMM007, node_types=(ast.Call,), check=_check_setattr),
)
