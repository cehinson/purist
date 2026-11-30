"""IMM: immutability of classes and their attributes. Core."""

import ast
import dataclasses
from collections.abc import Mapping
from typing import Final

from strictpy.config.model import ALL_ZONES, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import CallableT, ClassFacts, NamedT
from strictpy.semantic.properties import with_reason
from strictpy.semantic.view import SemanticView
from strictpy.syntax.classes import (
    TYPED_DICT_BASES,
    base_name,
    classify,
    local_exception_names,
    record_decorator,
)
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import Diagnostics, on, on_typed
from strictpy.syntax.index import Kind
from strictpy.syntax.patterns import is_fresh_mutable
from strictpy.syntax.scopes import parameters

FIELD_FACTORIES: Final = frozenset(
    {
        "attr.attrib",
        "attr.field",
        "attr.ib",
        "attrs.field",
        "dataclasses.field",
        "msgspec.field",
        "pydantic.Field",
        "pydantic.PrivateAttr",
        "sqlalchemy.Column",
        "sqlalchemy.orm.column_property",
        "sqlalchemy.orm.mapped_column",
        "sqlalchemy.orm.relationship",
        "sqlmodel.Field",
        "sqlmodel.Relationship",
    }
)
"""Calls whose result, assigned in a class body, declares a field rather than shared state."""
CTYPES_LAYOUTS: Final = frozenset(
    f"ctypes.{name}"
    for name in ("Structure", "Union", "BigEndianStructure", "LittleEndianStructure")
)
CTYPES_LAYOUT_ATTRIBUTES: Final = frozenset({"_fields_", "_anonymous_"})
"""ctypes reads these lists once, when the class is created."""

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
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a mutable record can change under anyone who holds it.",
    fix="use `@dataclass(frozen=True)` (attrs: `@frozen`; pydantic: `frozen=True`).",
)
IMM006: Final = RuleMeta(
    id="IMM006",
    in_tests=False,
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


def _check_core_class(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    if classify(node, ctx, local_exception_names(ctx.tree, ctx)) is not Kind.PLAIN:
        return ()
    if any(base_name(base, ctx) in TYPED_DICT_BASES for base in node.bases):
        what = f"core class `{node.name}` is a `TypedDict`, a plain dict at runtime"
    else:
        what = f"core class `{node.name}` is a plain class"
    return (ctx.diagnostic(IMM001, node, what),)


def _check_frozen(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    if classify(node, ctx, frozenset()) is not Kind.MUTABLE_RECORD:
        return ()
    record = record_decorator(node, ctx)
    anchor = node if record is None else record[0]
    return (ctx.diagnostic(IMM002, anchor, f"`{node.name}` is not frozen"),)


def _check_class_attributes(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    ctypes_layout = any(ctx.qualified_name(base) in CTYPES_LAYOUTS for base in node.bases)
    return tuple(
        ctx.diagnostic(IMM006, stmt, f"class attribute `{node.name}.{name}` is a mutable value")
        for stmt in node.body
        for name, value in _class_assignments(stmt)
        if not (name.startswith("__") and name.endswith("__"))
        and not (ctypes_layout and name in CTYPES_LAYOUT_ATTRIBUTES)
        and is_fresh_mutable(value, ctx)
    )


def _declares_field(value: ast.expr, ctx: FileContext) -> bool:
    """`x = attr.ib()`, `name: str = Field(...)`, `id = Column(...)`: a field declaration."""
    return isinstance(value, ast.Call) and ctx.qualified_name(value.func) in FIELD_FACTORIES


def _class_assignments(stmt: ast.stmt) -> tuple[tuple[str, ast.expr], ...]:
    match stmt:
        case ast.Assign(targets=targets, value=value):
            return tuple((target.id, value) for target in targets if isinstance(target, ast.Name))
        case ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value):
            return ((name, value),)
        case _:
            return ()


def _check_setattr(node: ast.Call, ctx: FileContext) -> Diagnostics:
    function = ctx.enclosing_function(node)
    if function is None or _is_dunder(function.name):
        return ()  # construction, or the class's own `__setattr__`, `__copy__`, ...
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
    why="returned data gets shared, and shared data must not change.",
    fix="return a tuple, frozenset, MappingProxyType, or frozen value, or yield them lazily.",
)
LAZY_SEQUENCES: Final = frozenset(
    f"{module}.{name}"
    for module in ("typing", "collections.abc")
    for name in ("Iterator", "Generator", "AsyncIterator", "AsyncGenerator")
)
"""Return types of a lazy sequence: each call makes a fresh one, which the caller owns."""
IMM005: Final = RuleMeta(
    id="IMM005",
    title="Core parameters are immutable or read-only",
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="a read-only type promises the caller their data is not changed.",
    fix="accept `Sequence`, `Mapping`, `AbstractSet`, `Iterable`, or an immutable type.",
)
IMM006_TYPED: Final = dataclasses.replace(IMM006, level=Level.TYPED)


type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _check_fields(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None or not (facts.frozen_record is True or facts.is_named_tuple):
        return ()
    field_types = {field.name: field.type for field in facts.fields}
    found: list[Diagnostic] = []
    for stmt in node.body:
        if not (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)):
            continue
        name = stmt.target.id
        field_type = field_types.get(name)
        if field_type is None or judge.holds_collaborator(field_type):
            continue
        reason = judge.mutable_reason(field_type)
        if reason is not None:
            what = f"field `{node.name}.{name}` has mutable type `{judge.describe(field_type)}`"
            found.append(ctx.diagnostic(IMM003, stmt, with_reason(what, reason)))
    return tuple(found)


def _check_returns(node: Function, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    signature = view.signature(node)
    if signature is None or _is_dunder(node.name):
        return ()
    returns = signature.returns
    if isinstance(returns, NamedT) and returns.fullname in LAZY_SEQUENCES:
        # A fresh lazy sequence per call, owned by the caller: what it yields must be
        # immutable (and, for a generator, what it returns), not the iterator itself.
        args = returns.args
        produced = (args[0], *args[2:3]) if args else ()
        reason = next((r for t in produced if (r := judge.mutable_reason(t)) is not None), None)
    else:
        reason = judge.mutable_reason(returns)
    if reason is None:
        return ()
    what = f"`{node.name}` returns `{judge.describe(returns)}`, which is mutable"
    return (ctx.diagnostic(IMM004, node, with_reason(what, reason)),)


def _check_params(node: Function, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    signature = view.signature(node)
    if signature is None or _is_dunder(node.name):
        return ()  # dunder signatures are fixed by the protocols they implement
    receiver = _receiver_name(node, ctx)
    args = {arg.arg: arg for arg in parameters(node)}
    found: list[Diagnostic] = []
    for param in signature.params:
        reason = judge.mutable_reason(param.type, read_only_ok=True)
        if param.name == receiver or reason is None:
            continue
        what = f"parameter `{param.name}` has mutable type `{judge.describe(param.type)}`"
        found.append(ctx.diagnostic(IMM005, args.get(param.name, node), with_reason(what, reason)))
    return tuple(found)


def _check_typed_class_attributes(
    node: ast.ClassDef, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    judge = view.judge
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if facts is None or facts.is_enum:
        return ()
    attributes = {attribute.name: attribute for attribute in facts.class_attributes}
    found: list[Diagnostic] = []
    for stmt in node.body:
        for name, value in _class_assignments(stmt):
            attribute = attributes.get(name)
            if (
                attribute is None
                or (facts.is_model and name == "model_config")
                or _declares_field(value, ctx)
                or judge.is_descriptor(attribute.type)
                # `visit_Neg = _make_unop("-")` or `__radd__ = __add__`: a method, not a value
                or isinstance(attribute.type, CallableT)
            ):
                continue
            reason = judge.mutable_reason(attribute.type)
            if reason is not None:
                shown = judge.describe(attribute.type)
                what = f"class attribute `{node.name}.{name}` has mutable type `{shown}`"
                found.append(ctx.diagnostic(IMM006_TYPED, stmt, with_reason(what, reason)))
            elif (
                facts.is_plain
                and not attribute.is_final
                and not judge.has_unknown_base(facts)
                and not _overridden(facts, name, view.judge.classes)
            ):
                what = f"class attribute `{node.name}.{name}` is not `Final`"
                found.append(
                    ctx.diagnostic(IMM006_TYPED, stmt, what, fix="annotate it as `Final`.")
                )
    return tuple(found)


def _overridden(facts: ClassFacts, name: str, classes: Mapping[str, ClassFacts]) -> bool:
    """Whether a base class or a subclass also declares `name`.

    mypy forbids `Final` on either side of an override, so asking for it would be wrong.
    """
    bases = (classes.get(ancestor) for ancestor in facts.ancestors)
    subclasses = (c for c in classes.values() if facts.fullname in c.ancestors)
    return any(
        other is not None
        and other.fullname != facts.fullname
        and any(a.name == name for a in other.class_attributes)
        for other in (*bases, *subclasses)
    )


def _receiver_name(func: Function, ctx: FileContext) -> str | None:
    if not ctx.is_method(func):
        return None
    positional = (*func.args.posonlyargs, *func.args.args)
    return positional[0].arg if positional else None


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


RULES: Final = (
    on(IMM001, ast.ClassDef, _check_core_class),
    on(IMM002, ast.ClassDef, _check_frozen),
    on_typed(IMM003, ast.ClassDef, _check_fields),
    on_typed(IMM004, ast.FunctionDef, _check_returns),
    on_typed(IMM004, ast.AsyncFunctionDef, _check_returns),
    on_typed(IMM005, ast.FunctionDef, _check_params),
    on_typed(IMM005, ast.AsyncFunctionDef, _check_params),
    on(IMM006, ast.ClassDef, _check_class_attributes),
    on_typed(IMM006_TYPED, ast.ClassDef, _check_typed_class_attributes),
    on(IMM007, ast.Call, _check_setattr),
)
