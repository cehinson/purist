"""Domains: the values a location can hold. Core.

A domain is what abstract interpretation calls an abstract value: a finite set of values
(`True`, `Status.OPEN`, `"paid"`, `None`), a numeric range (the interval domain), and
whether values purist can't see may come in too (top). A location with no domain is
unknown, and rules say nothing about it.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import reduce
from types import MappingProxyType
from typing import Final, final, override

from purist.model.diagnostics import Span
from purist.semantic.facts import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
)
from purist.semantic.properties import TypeJudge

MAX_VALUES: Final = 64
"""More values than this and a domain is open: a limit where purist stops, not a threshold
for users."""


@final
@dataclass(frozen=True, slots=True, order=True)
class EnumMember:
    """`Status.OPEN`, by the enum's full name and the member's name."""

    enum: str
    name: str

    @override
    def __str__(self) -> str:
        return f"{self.enum.rsplit('.', 1)[-1]}.{self.name}"


type Raw = bool | int | float | str | EnumMember | None


@final
@dataclass(frozen=True, slots=True)
class Value:
    """One value. `kind` keeps `True` apart from `1`, which Python treats as equal."""

    kind: str
    raw: Raw

    @staticmethod
    def of(raw: Raw) -> Value:
        """The value, with `1.0` as `1` so numbers compare by value."""
        if isinstance(raw, float) and raw.is_integer():
            return Value("int", int(raw))
        return Value(type(raw).__name__, raw)

    @property
    def number(self) -> float | None:
        """The value as a number, unless it is not one (a bool is not)."""
        match self.raw:
            case bool() | str() | EnumMember() | None:
                return None
            case int() | float():
                return float(self.raw)

    @property
    def truthy(self) -> bool:
        """What `if value:` decides: an enum member is truthy."""
        match self.raw:
            case EnumMember():
                return True
            case bool() | int() | float() | str() | None:
                return bool(self.raw)

    @override
    def __str__(self) -> str:
        match self.raw:
            case EnumMember():
                return str(self.raw)
            case str():
                return repr(self.raw)
            case bool() | int() | float() | None:
                return str(self.raw)


@final
@dataclass(frozen=True, slots=True)
class Interval:
    """A range of numbers, bounds included; None is unbounded. `integral` for `int`, where
    `x > 3` is `x >= 4`."""

    low: float | None
    high: float | None
    integral: bool

    def join(self, other: Interval) -> Interval:
        low = None if self.low is None or other.low is None else min(self.low, other.low)
        high = None if self.high is None or other.high is None else max(self.high, other.high)
        return Interval(low, high, self.integral and other.integral)

    def holds(self, number: float) -> bool:
        if self.integral and not float(number).is_integer():
            return False
        return (self.low is None or number >= self.low) and (
            self.high is None or number <= self.high
        )


@final
@dataclass(frozen=True, slots=True)
class Domain:
    """What a location can hold."""

    values: frozenset[Value] = frozenset()
    """Values known to flow in, other than numbers in `numbers`."""
    numbers: Interval | None = None
    """Numbers that aren't a finite set: an `int` or `float` with these bounds."""
    opened_by: tuple[str, ...] = ()
    """Where values purist can't list come in (a type such as `str`, or a line that writes
    one); empty means the domain is closed."""

    @property
    def is_closed(self) -> bool:
        return not self.opened_by and self.numbers is None

    def join(self, other: Domain) -> Domain:
        numbers = (
            self.numbers
            if other.numbers is None
            else other.numbers
            if self.numbers is None
            else self.numbers.join(other.numbers)
        )
        values = self.values | other.values
        opened = tuple(dict.fromkeys((*self.opened_by, *other.opened_by)))
        if len(values) > MAX_VALUES:
            return Domain(frozenset(), numbers, (*opened, "too many values"))
        return Domain(values, numbers, opened)


@final
@dataclass(frozen=True, slots=True)
class FieldValues:
    """Everything the project writes into one field."""

    domain: Domain
    first_set: MappingProxyType[Value, Span]
    """Where each value is first written, for messages."""
    set_by_code: bool = True
    """Some code sets it, besides its default: a field only ever given its default is a
    setting, which users may change from outside."""


type Shape = Value | None
"""What a construction puts in one field, as far as a pattern goes: a literal, or None
for any other value."""


@final
@dataclass(frozen=True, slots=True)
class Construction:
    """One call that builds a project class, naming every field."""

    shapes: tuple[tuple[str, Shape], ...]
    """Each field's name, with the literal it is given, or None; empty when purist
    can't read the call (unpacked arguments, fields left to their defaults)."""
    span: Span


INTS: Final = Interval(None, None, integral=True)
FLOATS: Final = Interval(None, None, integral=False)
BOOLS: Final = Domain(frozenset({Value.of(raw=True), Value.of(raw=False)}))
NONE: Final = Domain(frozenset({Value.of(None)}))


def domain_of_type(t: TypeRef, judge: TypeJudge) -> Domain | None:
    """The domain a declared type allows, or None when purist can't say (a class, `Any`,
    a type variable). `str` is open: any string may come in."""
    match t:
        case NamedT(fullname="builtins.bool"):
            return BOOLS
        case NamedT(fullname="builtins.int"):
            return Domain(numbers=INTS)
        case NamedT(fullname="builtins.float"):
            return Domain(numbers=FLOATS)
        case NamedT(fullname="builtins.str"):
            return Domain(opened_by=("`str`",))
        case NamedT(fullname=name):
            members = enum_members(name, judge)
            return None if members is None else Domain(frozenset(members))
        case LiteralT(fallback=fallback, value=str(written)):
            value = literal_value(fallback, written, judge)
            return None if value is None else Domain(frozenset({value}))
        case NoneT():
            return NONE
        case UnionT(members=members):
            domains = tuple(domain_of_type(member, judge) for member in members)
            if any(d is None for d in domains):
                return None
            return reduce(Domain.join, (d for d in domains if d is not None), Domain())
        case LiteralT() | TupleT() | CallableT() | TypeObjT() | TypeVarT() | AnyT() | UnknownT():
            return None


def enum_members(name: str, judge: TypeJudge) -> tuple[Value, ...] | None:
    """An enum's members, or None if `name` isn't an enum with members purist can see.
    Members are the variables its body sets; names with underscores are Enum's own."""
    facts = judge.classes.get(name)
    if facts is None or not facts.is_enum or facts.has_unknown_base:
        return None
    members = tuple(
        Value.of(EnumMember(name, v.name))
        for v in facts.class_attributes
        if not v.name.startswith("_")
    )
    return members or None


def literal_value(fallback: str, written: str, judge: TypeJudge) -> Value | None:
    """The value of a `Literal` type as the backend writes it: `'a'`, `3`, `True`, or an
    enum member's full name."""
    match fallback:
        case "builtins.str" | "builtins.int" | "builtins.bool":
            try:
                raw = ast.literal_eval(written)
            except (ValueError, SyntaxError):
                return None
            return Value.of(raw) if isinstance(raw, str | int | bool) else None
        case _ if enum_members(fallback, judge) is not None:
            return Value.of(EnumMember(fallback, written.rsplit(".", 1)[-1]))
        case _:
            return None
