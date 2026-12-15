"""Tell type aliases (`Shape = Circle | Square`) from constants (`MODE = READ | WRITE`). Core."""

import ast
import builtins
from collections.abc import Mapping
from enum import Enum
from types import MappingProxyType
from typing import Final

from purist.semantic import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    SemanticView,
    TupleT,
    TypeObjT,
    TypeVarT,
    UnionT,
    UnknownT,
)
from purist.syntax.context import FileContext
from purist.syntax.index import Kind

TYPE_MODULES: Final = frozenset({"typing", "typing_extensions", "collections.abc"})
"""Modules whose capitalized names are types, or build them: `Union`, `Mapping`."""


class Reading(Enum):
    """What the right side of an assignment is."""

    TYPE = "a type, so the assignment is a type alias"
    VALUE = "a value, so the assignment is a constant"
    UNKNOWN = "could be either: `Final` would break it if it is a type"


def read_assignments(
    statements: tuple[ast.stmt, ...], ctx: FileContext
) -> MappingProxyType[ast.stmt, Reading]:
    """What each `name = value` among a module's statements assigns. Names are read in
    order, so an alias of an alias is a type too."""
    names: dict[str, Reading] = {}
    found: dict[ast.stmt, Reading] = {}
    for stmt in statements:
        match stmt:
            case ast.ClassDef(name=name) | ast.TypeAlias(name=ast.Name(id=name)):
                names[name] = Reading.TYPE
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                names[name] = Reading.VALUE
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                reading = _read(value, names, ctx)
                if reading is Reading.UNKNOWN and ctx.semantic is not None:
                    reading = _as_checked(name, value, ctx.semantic)
                found[stmt] = reading
                # `UserId = NewType(...)` is no alias, but `UserId | None` is one.
                names[name] = Reading.UNKNOWN if isinstance(value, ast.Call) else reading
            case ast.AnnAssign(target=ast.Name(id=name), annotation=annotation):
                names[name] = Reading.TYPE if is_type_alias(annotation, ctx) else Reading.VALUE
            case _:
                pass
    return MappingProxyType(found)


def is_type_alias(annotation: ast.expr, ctx: FileContext) -> bool:
    """The `TypeAlias` of `Name: TypeAlias = ...`, which may be quoted."""
    match annotation:
        case ast.Constant(value="TypeAlias" | "typing.TypeAlias"):
            return True
        case _:
            return ctx.is_typing_name(annotation, "TypeAlias")


def _as_checked(name: str, value: ast.expr, view: SemanticView) -> Reading:
    """The type checker's answer: it keeps an alias apart from the module's variables.
    Unknown where it has no type, as for a name from a package without types."""
    variable = view.variable(name)
    match view.type_of(value) if variable is None else variable.type:
        case None | AnyT() | UnknownT():
            return Reading.UNKNOWN
        case (
            NamedT()
            | TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
        ):
            return Reading.TYPE if variable is None else Reading.VALUE


def _read(expr: ast.expr, names: Mapping[str, Reading], ctx: FileContext) -> Reading:
    match expr:
        case ast.Name(id=name) if name in names and name not in ctx.imports:
            return names[name]
        case ast.Name() | ast.Attribute():
            return _read_name(_full_name(expr, ctx), ctx)
        case ast.Subscript(value=form):
            # `Color["RED"]` is a member of the enum, not a type.
            enum = _is_enum(_full_name(form, ctx), ctx)
            return Reading.VALUE if enum else _read(form, names, ctx)
        case ast.BinOp(left=left, op=ast.BitOr(), right=right):
            sides = {_read(left, names, ctx), _read(right, names, ctx)}
            if Reading.TYPE in sides or _is_none(left) or _is_none(right):
                return Reading.TYPE
            return Reading.VALUE if Reading.VALUE in sides else Reading.UNKNOWN
        case _:
            return Reading.VALUE


def _read_name(full: str, ctx: FileContext) -> Reading:
    """What a full name is, where that is sure without types. Any other name may be a
    class: `datetime.datetime` is one, `re.I` is not."""
    module, _, name = full.rpartition(".")
    if full in ctx.index.classes:
        return Reading.TYPE
    if _is_enum(module, ctx):
        return Reading.VALUE
    if module == "builtins" and hasattr(builtins, name):
        return Reading.TYPE if isinstance(getattr(builtins, name), type) else Reading.VALUE
    if module in TYPE_MODULES and name != "TYPE_CHECKING":
        return Reading.TYPE if name[:1].isupper() else Reading.VALUE
    return Reading.UNKNOWN


def _full_name(expr: ast.expr, ctx: FileContext) -> str:
    """The expression's full name, as one of this module's if it isn't imported."""
    return ctx.qualified_name(expr) or f"{ctx.module}.{ast.unparse(expr)}"


def _is_enum(full: str, ctx: FileContext) -> bool:
    entry = ctx.index.classes.get(full)
    return entry is not None and entry.kind is Kind.ENUM


def _is_none(expr: ast.expr) -> bool:
    return isinstance(expr, ast.Constant) and expr.value is None
