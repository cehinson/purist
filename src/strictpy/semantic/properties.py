"""Judgments about types: deep immutability, read-only views, closed types. Core.

These are strictpy's own rules about types. Backends only describe types; they never
decide whether one is immutable.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from strictpy.semantic.facts import (
    AnyT,
    CallableT,
    ClassFacts,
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

IMMUTABLE_SCALARS: Final = frozenset(
    {
        "builtins.bool",
        "builtins.bytes",
        "builtins.complex",
        "builtins.ellipsis",
        "builtins.float",
        "builtins.int",
        "builtins.range",
        "builtins.slice",
        "builtins.str",
        "builtins.type",
        "datetime.date",
        "datetime.datetime",
        "datetime.time",
        "datetime.timedelta",
        "datetime.timezone",
        "datetime.tzinfo",
        "decimal.Decimal",
        "fractions.Fraction",
        "ipaddress.IPv4Address",
        "ipaddress.IPv4Network",
        "ipaddress.IPv6Address",
        "ipaddress.IPv6Network",
        "pathlib.Path",
        "pathlib.PosixPath",
        "pathlib.PurePath",
        "pathlib.PurePosixPath",
        "pathlib.PureWindowsPath",
        "pathlib.WindowsPath",
        "re.Pattern",
        "types.NoneType",
        "uuid.UUID",
        "zoneinfo.ZoneInfo",
    }
)
IMMUTABLE_CONTAINERS: Final = frozenset(
    {"builtins.frozenset", "builtins.frozendict", "builtins.tuple", "types.MappingProxyType"}
)
READ_ONLY_VIEWS: Final = frozenset(
    f"{module}.{name}"
    for module in ("typing", "collections.abc")
    for name in (
        "AbstractSet",
        "Collection",
        "Container",
        "ItemsView",
        "Iterable",
        "KeysView",
        "Mapping",
        "Reversible",
        "Sequence",
        "Set",
        "ValuesView",
    )
)
MUTABLE_CONTAINERS: Final = frozenset(
    {
        "array.array",
        "builtins.bytearray",
        "builtins.dict",
        "builtins.list",
        "builtins.set",
        "collections.Counter",
        "collections.OrderedDict",
        "collections.defaultdict",
        "collections.deque",
        "numpy.ndarray",
    }
)


@final
@dataclass(frozen=True, slots=True)
class TypeJudge:
    """Answers questions about types, using the project's class facts."""

    classes: MappingProxyType[str, ClassFacts]
    extra_immutable: frozenset[str]
    """Third-party types the project declares immutable (`immutable_types`)."""
    first_party: frozenset[str]

    def is_deeply_immutable(self, t: TypeRef) -> bool:
        """True if no value of this type can change, at any depth."""
        return self._immutable(t, frozenset(), read_only_ok=False)

    def is_read_only(self, t: TypeRef) -> bool:
        """Deeply immutable, or a read-only view (`Sequence`, `Mapping`, ...) of such values."""
        return self._immutable(t, frozenset(), read_only_ok=True)

    def holds_collaborator(self, t: TypeRef) -> bool:
        """A service or protocol (or a union with one): a dependency, not data.

        Containers like `list` and `dict` are data even though they are plain classes.
        """
        match t:
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                if facts is None or self.is_mutable_container(t):
                    return False
                return facts.is_service or facts.is_protocol
            case UnionT(members=members):
                return any(self.holds_collaborator(member) for member in members)
            case (
                TupleT()
                | LiteralT()
                | CallableT()
                | TypeObjT()
                | NoneT()
                | TypeVarT()
                | AnyT()
                | UnknownT()
            ):
                return False

    def is_mutable_container(self, t: TypeRef) -> bool:
        """A builtin or stdlib container that can be changed in place."""
        match t:
            case NamedT(fullname=name):
                return name in MUTABLE_CONTAINERS or any(
                    base in MUTABLE_CONTAINERS for base in self._mro(name)
                )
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
            ):
                return False

    def is_closed(self, t: TypeRef) -> bool:
        """A type with a fixed set of variants, which `match` can cover exhaustively."""
        match t:
            case LiteralT() | NoneT():
                return True
            case UnionT(members=members):
                return all(self.is_closed(member) for member in members)
            case NamedT(fullname="builtins.bool"):
                return True
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                if facts is None:
                    return False
                return facts.is_enum or facts.is_final or self._effectively_final(facts)
            case TupleT() | CallableT() | TypeObjT() | TypeVarT() | AnyT() | UnknownT():
                return False

    def describe(self, t: TypeRef) -> str:
        """A short, readable form of a type for messages."""
        match t:
            case NamedT(fullname=name, args=()):
                return _short(name)
            case NamedT(fullname=name, args=args):
                return f"{_short(name)}[{', '.join(self.describe(a) for a in args)}]"
            case TupleT(items=items, variadic=True):
                return f"tuple[{self.describe(items[0])}, ...]"
            case TupleT(items=items):
                return f"tuple[{', '.join(self.describe(i) for i in items)}]"
            case UnionT(members=members):
                return " | ".join(self.describe(m) for m in members)
            case LiteralT(fallback=name):
                return f"Literal[{_short(name)}]"
            case CallableT():
                return "Callable"
            case TypeObjT(fullname=name):
                return f"type[{_short(name)}]"
            case NoneT():
                return "None"
            case TypeVarT(name=name):
                return name
            case AnyT():
                return "Any"
            case UnknownT(description=description):
                return description

    def _immutable(self, t: TypeRef, seen: frozenset[str], *, read_only_ok: bool) -> bool:
        match t:
            case NoneT() | LiteralT() | CallableT() | TypeObjT() | TypeVarT():
                return True
            case AnyT() | UnknownT():
                return False
            case TupleT(items=items):
                return all(self._immutable(i, seen, read_only_ok=read_only_ok) for i in items)
            case UnionT(members=members):
                return all(self._immutable(m, seen, read_only_ok=read_only_ok) for m in members)
            case NamedT(fullname=name, args=args):
                if read_only_ok and name == "builtins.object":
                    return True  # nothing can be changed through `object` without narrowing
                if name in IMMUTABLE_CONTAINERS or (read_only_ok and name in READ_ONLY_VIEWS):
                    return all(self._immutable(a, seen, read_only_ok=read_only_ok) for a in args)
                if name in IMMUTABLE_SCALARS or self._declared_immutable(name):
                    return True
                return self._immutable_class(name, seen, read_only_ok=read_only_ok)

    def _immutable_class(self, name: str, seen: frozenset[str], *, read_only_ok: bool) -> bool:
        if name in seen:
            return True
        facts = self.classes.get(name)
        if facts is None:
            return False
        if facts.is_enum or facts.is_exception:
            return True
        if facts.is_protocol:
            # First-party protocols describe values; stdlib ones (Iterator, ...) are state.
            return self._is_first_party(facts)
        if facts.is_newtype:
            return any(
                self._immutable(NamedT(base), seen | {name}, read_only_ok=read_only_ok)
                for base in facts.ancestors[1:2]
            )
        if facts.frozen_record is True or facts.is_named_tuple:
            return all(
                self._immutable(f.type, seen | {name}, read_only_ok=read_only_ok)
                for f in facts.fields
            )
        return False

    def _effectively_final(self, facts: ClassFacts) -> bool:
        """First-party concrete classes can't be subclassed (SUM004), so they are closed."""
        return self._is_first_party(facts) and not (
            facts.is_protocol or facts.is_abstract or facts.is_exception
        )

    def _declared_immutable(self, name: str) -> bool:
        """Listed in `immutable_types`, or a subclass of a listed type."""
        return name in self.extra_immutable or any(
            base in self.extra_immutable for base in self._mro(name)
        )

    def _is_first_party(self, facts: ClassFacts) -> bool:
        return facts.module.split(".", maxsplit=1)[0] in self.first_party

    def _mro(self, name: str) -> tuple[str, ...]:
        facts = self.classes.get(name)
        return () if facts is None else facts.ancestors


def _short(fullname: str) -> str:
    """The last part of a dotted name: `typing.Mapping` gives `Mapping`."""
    return fullname.rsplit(".", maxsplit=1)[-1]
