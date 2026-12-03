"""Type facts: what a type backend tells purist. Core.

Backends (mypy today) lower their own type objects into these frozen values. Rules never
see a backend's types. Expression types are keyed by source span, which matches the stdlib
`ast` spans the rules already walk.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import final

from purist.model.diagnostics import Diagnostic
from purist.semantic.ownership import Returns


@final
@dataclass(frozen=True, slots=True)
class NamedT:
    """An instance of a class with type arguments, e.g. `NamedT("builtins.list", (INT,))`."""

    fullname: str
    args: tuple[TypeRef, ...] = ()
    alias: str | None = field(default=None, compare=False)
    """The type alias it was written as (`JsonValue`), for messages. Not part of equality."""


@final
@dataclass(frozen=True, slots=True)
class TupleT:
    """A tuple. `variadic` means `tuple[T, ...]`, with `items == (T,)`."""

    items: tuple[TypeRef, ...]
    variadic: bool


@final
@dataclass(frozen=True, slots=True)
class UnionT:
    """A union of types."""

    members: tuple[TypeRef, ...]
    alias: str | None = field(default=None, compare=False)
    """The type alias it was written as (`Detail`), for messages. Not part of equality."""


@final
@dataclass(frozen=True, slots=True)
class LiteralT:
    """A literal value. `fallback` is its class (`builtins.int`, or the enum for a member)."""

    fallback: str
    value: str | None = None
    """How it is written: `'websocket.send'`, `3`, `Color.RED`."""


@final
@dataclass(frozen=True, slots=True)
class CallableT:
    """A function or other callable value."""


@final
@dataclass(frozen=True, slots=True)
class TypeObjT:
    """A class object itself, e.g. the callee in `Service(...)`."""

    fullname: str


@final
@dataclass(frozen=True, slots=True)
class NoneT:
    """`None`."""


@final
@dataclass(frozen=True, slots=True)
class TypeVarT:
    """A type variable. The caller decides what it is."""

    name: str


@final
@dataclass(frozen=True, slots=True)
class AnyT:
    """`Any`, explicit or from untyped code."""


@final
@dataclass(frozen=True, slots=True)
class UnknownT:
    """A type the backend could not describe (Never, partial types, ...)."""

    description: str


type TypeRef = (
    NamedT | TupleT | UnionT | LiteralT | CallableT | TypeObjT | NoneT | TypeVarT | AnyT | UnknownT
)


def as_named(t: TypeRef | None) -> NamedT | None:
    """`t` if it is an instance of a class."""
    match t:
        case NamedT():
            return t
        case (
            TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return None


def as_class_object(t: TypeRef | None) -> TypeObjT | None:
    """`t` if it is a class object itself."""
    match t:
        case TypeObjT():
            return t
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
            return None


def as_union(t: TypeRef | None) -> UnionT | None:
    """`t` if it is a union."""
    match t:
        case UnionT():
            return t
        case (
            NamedT()
            | TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return None


def is_callable(t: TypeRef | None) -> bool:
    """Whether `t` is a function or another callable value."""
    match t:
        case CallableT():
            return True
        case (
            NamedT()
            | TupleT()
            | UnionT()
            | LiteralT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return False


type SpanKey = tuple[int, int, int, int]
"""(line, col, end_line, end_col), as in `ast`."""


@final
@dataclass(frozen=True, slots=True)
class Param:
    """One function parameter."""

    name: str
    type: TypeRef


@final
@dataclass(frozen=True, slots=True)
class Signature:
    """A function's parameter and return types."""

    params: tuple[Param, ...]
    returns: TypeRef


@final
@dataclass(frozen=True, slots=True)
class Variable:
    """A module-level or class-level variable."""

    name: str
    type: TypeRef
    is_final: bool


@final
@dataclass(frozen=True, slots=True)
class ClassFacts:
    """What purist needs to know about a class, wherever it is defined."""

    fullname: str
    module: str
    ancestors: tuple[str, ...]
    is_protocol: bool
    is_enum: bool
    is_final: bool
    is_abstract: bool
    is_exception: bool
    is_named_tuple: bool
    is_newtype: bool
    frozen_record: bool | None
    """True for a frozen dataclass/attrs class, False for a mutable one, None if neither."""
    fields: tuple[Variable, ...]
    """Fields of dataclass, attrs, and NamedTuple classes."""
    class_attributes: tuple[Variable, ...]
    """Other variables assigned in the class body."""
    is_model: bool = False
    """A pydantic model. `frozen_record` None means its config could not be resolved."""
    config_ref: str | None = None
    """For `model_config = NAME`: the full name of NAME, resolved by purist."""
    methods: frozenset[str] = frozenset()
    """Names of the class's methods, including inherited ones."""
    is_typed_dict: bool = False
    """A `TypedDict`: a plain `dict` at runtime."""
    attribute_types: tuple[TypeRef, ...] = ()
    """Types of every variable the class itself defines, including `self.x = ...`."""
    has_unknown_base: bool = False
    """A base class could not be resolved (a missing library), so the class is half-known."""
    has_state: bool = True
    """The class itself defines variables (typed or not), in its body or via `self.x = ...`.
    A `Final` constant isn't state, nor is a `ClassVar` declared without a value."""
    abstract_methods: frozenset[str] = frozenset()
    """Methods and properties marked `@abstractmethod`, its own and inherited, that it
    doesn't implement. A protocol's methods with empty bodies aren't among them: Python
    doesn't enforce those."""
    is_abc: bool = False
    """Its metaclass is `ABCMeta`, so Python refuses to create it while `abstract_methods`
    has any."""
    inherited_methods: tuple[tuple[str, str], ...] = ()
    """(method, base) for each method a base defines, with the nearest base defining it;
    `object` is left out."""
    is_stdlib: bool = False
    """Defined in the standard library."""

    @property
    def is_value(self) -> bool:
        """A value class: frozen record, NamedTuple, enum, or exception."""
        return (
            self.frozen_record is True or self.is_named_tuple or self.is_enum or self.is_exception
        )

    @property
    def is_plain(self) -> bool:
        """A plain class: not a value, record, model, protocol, newtype, or TypedDict.

        Whether a plain class is a service depends on what it holds; see
        `TypeJudge.is_service`.
        """
        return not (
            self.is_value
            or self.frozen_record is False
            or self.is_model
            or self.is_protocol
            or self.is_newtype
            or self.is_typed_dict
        )


@final
@dataclass(frozen=True, slots=True)
class ModuleTypes:
    """Types for one module."""

    module: str
    expressions: MappingProxyType[SpanKey, TypeRef]
    functions: MappingProxyType[tuple[int, str], Signature]
    """By (`def` line, name)."""
    variables: MappingProxyType[str, Variable]
    """Module-level variables defined in this module."""
    definitions: MappingProxyType[SpanKey, str] = MappingProxyType({})
    """For expressions that refer to a function or method: its full name."""
    inexhaustive_matches: frozenset[int] = frozenset()
    """Lines of `match` statements the checker found to miss a case."""


@final
@dataclass(frozen=True, slots=True)
class TypeFacts:
    """Everything a backend found for a project."""

    modules: MappingProxyType[str, ModuleTypes]
    classes: MappingProxyType[str, ClassFacts]
    type_errors: tuple[Diagnostic, ...]
    """The type checker's own errors, reported through purist."""
    canonical_names: MappingProxyType[str, str] = MappingProxyType({})
    """Requested names that are defined elsewhere than where they were named, and where:
    `socket.htons` is `_socket.htons`, `sqlalchemy.select.*` is
    `sqlalchemy.sql._selectable_constructors.select.*`. Call graphs use the latter."""
    unresolved: frozenset[str] = frozenset()
    """Top-level packages the checked files import that the backend could not find. Their
    classes and functions have no types, so rules that need types say nothing about them."""
    notes: tuple[str, ...] = ()
    """What the user should know about files the backend left out, and why."""
    returns: MappingProxyType[str, tuple[Returns, ...]] = MappingProxyType({})
    """Library functions the checked files call whose result may point into an argument,
    by their declared signatures, one per overload: `heapq.heappop` returns an item of its
    first argument, `copy.copy` a copy of it."""
