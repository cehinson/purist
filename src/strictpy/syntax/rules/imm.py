"""IMM: immutability of classes and their attributes. Core."""

import ast
import dataclasses
from typing import Final

from strictpy.config.model import ALL_ZONES, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.properties import TypeJudge
from strictpy.semantic.view import SemanticView
from strictpy.syntax.classes import classify, local_exception_names, record_decorator
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.index import Kind
from strictpy.syntax.patterns import is_fresh_mutable, parameters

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


IMM003: Final = RuleMeta(
    id="IMM003",
    title="Fields are deeply immutable",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="`frozen=True` is shallow: a frozen class holding a list can still change.",
    fix="use immutable field types: `tuple[...]`, `frozenset[...]`, frozen classes.",
)
IMM004: Final = RuleMeta(
    id="IMM004",
    title="Core returns deeply immutable values",
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="returned data gets shared, and shared data must not change. Iterators are "
    "single-use state.",
    fix="return a tuple, frozenset, MappingProxyType, or frozen value.",
)
IMM005: Final = RuleMeta(
    id="IMM005",
    title="Core parameters are immutable or read-only",
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="a read-only type promises the caller their data is not changed.",
    fix="accept `Sequence`, `Mapping`, `AbstractSet`, `Iterable`, or an immutable type.",
)
IMM006_TYPED: Final = dataclasses.replace(IMM006, level=Level.TYPED)


def _judge(ctx: FileContext) -> tuple[SemanticView, TypeJudge] | None:
    view = ctx.semantic
    return None if view is None else (view, view.judge)


def _check_fields(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    typed = _judge(ctx)
    if typed is None or not isinstance(node, ast.ClassDef):
        return ()
    view, judge = typed
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None or not (facts.frozen_record is True or facts.is_named_tuple):
        return ()
    field_types = {field.name: field.type for field in facts.fields}
    return tuple(
        ctx.diagnostic(
            IMM003,
            stmt,
            f"field `{node.name}.{name}` has mutable type `{judge.describe(field_type)}`",
        )
        for stmt in node.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
        for name in (stmt.target.id,)
        if (field_type := field_types.get(name)) is not None
        and not judge.is_deeply_immutable(field_type)
        and not judge.holds_collaborator(field_type)
    )


def _check_returns(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    typed = _judge(ctx)
    if typed is None or not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return ()
    view, judge = typed
    signature = view.signature(node)
    if signature is None or _is_dunder(node.name) or judge.is_deeply_immutable(signature.returns):
        return ()
    what = f"`{node.name}` returns `{judge.describe(signature.returns)}`, which is mutable"
    return (ctx.diagnostic(IMM004, node, what),)


def _check_params(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    typed = _judge(ctx)
    if typed is None or not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return ()
    view, judge = typed
    signature = view.signature(node)
    if signature is None or _is_dunder(node.name):
        return ()  # dunder signatures are fixed by the protocols they implement
    receiver = _receiver_name(node, ctx)
    args = {arg.arg: arg for arg in parameters(node)}
    return tuple(
        ctx.diagnostic(
            IMM005,
            args.get(param.name, node),
            f"parameter `{param.name}` has mutable type `{judge.describe(param.type)}`",
        )
        for param in signature.params
        if param.name != receiver and not judge.is_read_only(param.type)
    )


def _check_typed_class_attributes(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    typed = _judge(ctx)
    if typed is None or not isinstance(node, ast.ClassDef):
        return ()
    view, judge = typed
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None or facts.is_enum:
        return ()
    attributes = {attribute.name: attribute for attribute in facts.class_attributes}
    found: list[Diagnostic] = []
    for stmt in node.body:
        for name, _ in _class_assignments(stmt):
            attribute = attributes.get(name)
            if attribute is None or (facts.is_model and name == "model_config"):
                continue
            if not judge.is_deeply_immutable(attribute.type):
                shown = judge.describe(attribute.type)
                what = f"class attribute `{node.name}.{name}` has mutable type `{shown}`"
                found.append(ctx.diagnostic(IMM006_TYPED, stmt, what))
            elif facts.is_service and not attribute.is_final:
                what = f"class attribute `{node.name}.{name}` is not `Final`"
                found.append(
                    ctx.diagnostic(IMM006_TYPED, stmt, what, fix="annotate it as `Final`.")
                )
    return tuple(found)


def _receiver_name(func: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext) -> str | None:
    if not ctx.is_method(func):
        return None
    positional = (*func.args.posonlyargs, *func.args.args)
    return positional[0].arg if positional else None


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


_FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef)

RULES: Final = (
    SyntaxRule(meta=IMM001, node_types=(ast.ClassDef,), check=_check_core_class),
    SyntaxRule(meta=IMM002, node_types=(ast.ClassDef,), check=_check_frozen),
    SyntaxRule(meta=IMM003, node_types=(ast.ClassDef,), check=_check_fields),
    SyntaxRule(meta=IMM004, node_types=_FUNCTIONS, check=_check_returns),
    SyntaxRule(meta=IMM005, node_types=_FUNCTIONS, check=_check_params),
    SyntaxRule(meta=IMM006, node_types=(ast.ClassDef,), check=_check_class_attributes),
    SyntaxRule(meta=IMM006_TYPED, node_types=(ast.ClassDef,), check=_check_typed_class_attributes),
    SyntaxRule(meta=IMM007, node_types=(ast.Call,), check=_check_setattr),
)
