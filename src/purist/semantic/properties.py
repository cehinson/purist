"""Judgments about types: deep immutability, read-only views, closed types. Core.

These are purist's own rules about types. Backends only describe types; they never
decide whether one is immutable.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.config.model import is_within
from purist.semantic.facts import (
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
    as_named,
)
from purist.semantic.modules import EFFECT_MODULES, SHARED_BY_DESIGN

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


EXIT_METHODS: Final = frozenset({"__exit__", "__aexit__"})
CLOSE_METHODS: Final = frozenset({"close", "aclose", "shutdown", "cleanup", "terminate"})
"""A context manager with one of these has a lifetime: files, clients, executors, ..."""
STDLIB_NOT_RESOURCES: Final = frozenset(
    {"io.StringIO", "io.BytesIO", "_io.StringIO", "_io.BytesIO"}
)
"""In-memory buffers: closing them frees nothing."""
WITH_DOES_NOT_CLOSE: Final = frozenset({"sqlite3.Connection"})
"""`with` on these ends a transaction but leaves the resource open."""

DESCRIPTOR_METHODS: Final = frozenset({"__get__", "__set__"})

STDLIB_FRAMEWORK_GLOBALS: Final = frozenset(
    {
        "_contextvars.ContextVar",
        "argparse._ActionsContainer",
        "argparse._SubParsersAction",
        "contextvars.ContextVar",
        "logging.Logger",
    }
)
"""Mutable stdlib objects that belong at module level: loggers, context variables, and
command-line parsers with their argument groups. Declaring a parser does no I/O; parsing
(`args = parser.parse_args()`) does, and is still reported."""


@final
@dataclass(frozen=True, slots=True)
class _Lenience:
    """What a judgment lets pass besides deeply immutable values."""

    read_only: bool
    """Read-only views of immutable values, for parameters."""
    framework: bool
    """Framework globals, for module-level values in the shell."""


STATELESS_BASES: Final = frozenset(
    {"builtins.object", "abc.ABC", "typing.Generic", "typing_extensions.Generic"}
)
"""Bases that add no state to a class."""


@final
@dataclass(frozen=True, slots=True)
class _Culprit:
    """The part of a type that makes it mutable, and why."""

    label: str
    """Markdown for the part: "`list[int]`" or "`Interval.credits`"."""
    why: str
    """The rest of the sentence: "can be changed in place"."""
    is_field: bool = False
    unfrozen: str | None = None
    """The full name of the project class that is not frozen, when that is the cause."""


@final
@dataclass(frozen=True, slots=True)
class TypeJudge:
    """Answers questions about types, using the project's class facts."""

    classes: MappingProxyType[str, ClassFacts]
    extra_immutable: frozenset[str]
    """Third-party types the project declares immutable (`immutable_types`)."""
    first_party: frozenset[str]
    framework_globals: frozenset[str] = frozenset()
    """Mutable framework objects the shell may keep at module level (`framework_globals`)."""
    not_resources: frozenset[str] = frozenset()
    """Context managers with `close()` that need no `with` (`not_resources`)."""
    resources: frozenset[str] = frozenset()
    """Subclasses of `not_resources` that do need `with` (`resources`)."""
    closed_world: bool = True
    """Every subclass of a first-party class is in the project: true for applications,
    false for libraries, whose users subclass."""
    does_io: MappingProxyType[str, str] = MappingProxyType({})
    """First-party classes with an instance method that does I/O, from the call graph, and
    why (`purity.io_functions`)."""
    service_interfaces: frozenset[str] = frozenset()
    """First-party interfaces that a service implements (`with_service_interfaces`)."""
    open_classes: frozenset[str] = frozenset()
    """First-party ABCs given virtual subclasses with `.register`: their subclasses can't
    all be found, even in an application."""

    def with_service_interfaces(self) -> TypeJudge:
        """This judge, knowing which interfaces are service interfaces.

        An interface is one if a class implementing it is a service. That class may be a
        service because it holds another service interface, so this grows to a fixpoint.
        """
        found: frozenset[str] = frozenset()
        while True:
            judge = dataclasses.replace(self, service_interfaces=found)
            grown = found | frozenset(
                ancestor
                for name, facts in self.classes.items()
                if judge.is_service(name)
                for ancestor in facts.ancestors
                if judge.is_interface(ancestor)
            )
            if grown == found:
                return judge
            found = grown

    def is_resource(self, t: TypeRef) -> bool:
        """Something with a lifetime: a context manager that also has `close()` or similar.

        The nearest class in the MRO listed in `resources` or `not_resources` decides, so a
        server-side cursor stays a resource although plain cursors are not. A union is a
        resource if every member other than `None` is.
        """
        match t:
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                if (
                    facts is None
                    or not (facts.methods & EXIT_METHODS)
                    or not (facts.methods & CLOSE_METHODS)
                ):
                    return False
                skipped = self.not_resources | STDLIB_NOT_RESOURCES
                listed = (a for a in facts.ancestors if a in skipped or a in self.resources)
                return next(listed, None) not in skipped
            case UnionT(members=members):
                present = tuple(m for m in members if not isinstance(m, NoneT))
                return bool(present) and all(self.is_resource(m) for m in present)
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

    def with_leaves_open(self, t: TypeRef) -> bool:
        """`with` on this type does not close it (`sqlite3.Connection` only commits)."""
        return isinstance(t, NamedT) and any(
            name in WITH_DOES_NOT_CLOSE for name in (t.fullname, *self._mro(t.fullname))
        )

    def mutable_reason(
        self, t: TypeRef, *, read_only_ok: bool = False, framework_ok: bool = False
    ) -> str | None:
        """Why a value of type `t` can change, or None if it provably can't.

        `Any` and types purist can't read give None: a finding must be provable. With
        `read_only_ok`, read-only views (`Sequence`, `Mapping`, ...) of immutable values
        pass; with `framework_ok`, framework globals do. The reason is "" when `t` itself
        is a mutable container like `list`, which needs no explanation.
        """
        ok = _Lenience(read_only=read_only_ok, framework=framework_ok)
        culprit = self._culprit(t, frozenset(), ok=ok)
        if culprit is None:
            return None
        if self.is_mutable_container(t):
            return ""
        return f"{culprit.label} {culprit.why}"

    def unfrozen_class(self, t: TypeRef, *, read_only_ok: bool = False) -> str | None:
        """The project class that is not frozen, when that is why `t` can change: IMM002
        reports the class, and fixing it fixes every type built on it."""
        ok = _Lenience(read_only=read_only_ok, framework=False)
        culprit = self._culprit(t, frozenset(), ok=ok)
        return None if culprit is None else culprit.unfrozen

    def is_framework_global(self, t: TypeRef) -> bool:
        """A router, app, table, logger, ...: listed in `framework_globals`, or a subclass."""
        listed = self.framework_globals | STDLIB_FRAMEWORK_GLOBALS
        match t:
            case NamedT(fullname=name):
                return name in listed or any(base in listed for base in self._mro(name))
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

    def is_service(self, name: str) -> bool:
        """A first-party class with collaborators, as opposed to data with methods.

        Only evidence makes a plain class (see `ClassFacts.is_plain`) a service:
        - a public method (or `__init__`, `__call__`) does I/O (`PostgresListener.run()`
          connects to a database), though it holds only plain values like a URL; or
        - it holds, in an attribute that is never `None`, a resource, a third-party object
          such as a database engine or SDK client, a first-party Protocol (how injected
          dependencies are typed), another service, or a service interface.

        And from that evidence: an abstract class that a service implements is a service
        interface, and every class implementing it is a service too (`FakeClock`, because
        `SystemClock` reads the clock). Implementing or holding a value interface
        (`BaseSpecifier`, a Specification) is not evidence, and neither is an optional
        back-reference (`environment: Env | None` on a syntax tree node).

        A tree `Node`, a `Table` of rows, or a mutable entity is data, so building one
        anywhere is fine. So is a mapped entity (an ORM model, whose attributes are
        descriptors such as `Mapped[int]`), even if a method reads the clock. Classes whose
        bases purist can't resolve are never services: what they hold is unknown, and an
        unresolved base may be an ORM model's.
        """
        return self.service_reason(name) is not None

    def service_reason(self, name: str) -> str | None:
        """Why a class is a service (see `is_service`), for messages: "it does I/O: ...",
        "it implements `Clock`", or "it holds `repo`, a service `OrderRepo`"."""
        return self._service_reason(name, frozenset())

    def io_reason(self, name: str) -> str | None:
        """Why a class does I/O, if one of its instance methods does (see `does_io`)."""
        return next((self.does_io[a] for a in self._mro(name) if a in self.does_io), None)

    def is_interface(self, name: str) -> bool:
        """A first-party Protocol or abstract class: something services depend on."""
        facts = self.classes.get(name)
        return (
            facts is not None
            and self._is_first_party(facts)
            and (facts.is_protocol or facts.is_abstract or facts.ancestors[1:2] == ("abc.ABC",))
        )

    def is_shared(self, t: TypeRef) -> bool:
        """A shared object: a lock, event or queue (or one of them or `None`). Its users
        coordinate through the one instance, so sharing it is its purpose."""
        match t:
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                ancestors = (name,) if facts is None else facts.ancestors
                return any(a in SHARED_BY_DESIGN for a in ancestors)
            case UnionT(members=members):
                return all(self.is_shared(m) for m in members if not isinstance(m, NoneT))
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

    def is_descriptor(self, t: TypeRef) -> bool:
        """A class-level declaration such as an ORM column: it has `__get__` or `__set__`."""
        named = as_named(t)
        facts = None if named is None else self.classes.get(named.fullname)
        return facts is not None and bool(facts.methods & DESCRIPTOR_METHODS)

    def has_unknown_base(self, facts: ClassFacts) -> bool:
        """The class or one of its bases derives from a class purist couldn't resolve."""
        return any(
            f.has_unknown_base for a in facts.ancestors if (f := self.classes.get(a)) is not None
        )

    def holds_collaborator(self, t: TypeRef) -> bool:
        """A plain class or protocol (or a union with one): maybe a dependency, not data.

        Broader than `is_service`: a frozen record may hold any object it doesn't own.
        Containers like `list` and `dict` are data even though they are plain classes.
        """
        match t:
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                if facts is None or self.is_mutable_container(t):
                    return False
                return facts.is_plain or facts.is_protocol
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

    def _service_reason(self, name: str, seen: frozenset[str]) -> str | None:
        facts = self.classes.get(name)
        if facts is None or name in seen or not facts.is_plain or not self._is_first_party(facts):
            return None
        if self.has_unknown_base(facts):
            return None
        lineage = tuple(f for a in facts.ancestors if (f := self.classes.get(a)) is not None)
        own = tuple(f for f in lineage if self._is_first_party(f))
        mapped = any(self.is_descriptor(v.type) for f in own for v in f.attributes)
        io = self.io_reason(name)
        if io is not None and not mapped:
            return f"it does I/O: {io}"
        interface = next((a for a in facts.ancestors if a in self.service_interfaces), None)
        if interface is not None:
            return f"it implements `{_short(interface)}`, as services do"
        inner = seen | {name}
        return next(
            (
                f"it holds `{v.name}`, {what}"
                for f in own
                for v in f.attributes
                if (what := self._collaborator(v.type, inner)) is not None
            ),
            None,
        )

    def _collaborator(self, t: TypeRef, seen: frozenset[str]) -> str | None:
        """What makes an attribute's type a collaborator, if it is one."""
        match t:
            case NamedT(fullname=name):
                shown = self.describe(t)
                if self.is_mutable_container(t):
                    return None
                if self.is_resource(t):
                    return f"a resource `{shown}`"
                if self._is_dependency_protocol(name):
                    return f"typed as Protocol `{shown}`"
                if self._service_reason(name, seen) is not None:  # a service interface too
                    return f"a service `{shown}`"
                if self._is_library_object(name):
                    return f"a library object `{shown}`"
                return None
            case UnionT(members=members):
                # `X | None` is an optional or back-reference, set later if at all: a real
                # optional dependency shows itself when used, as I/O.
                if any(isinstance(member, NoneT) for member in members):
                    return None
                found = tuple((m, self._collaborator(m, seen)) for m in members)
                if all(what is not None for _, what in found):
                    return found[0][1]
                # Beside plain data, a Protocol is a value interface (`Renderable | str`): a
                # string can take its place. A concrete service still counts (`Clock | float`).
                return next(
                    (
                        what
                        for m, what in found
                        if what is not None
                        and not (isinstance(m, NamedT) and self._is_dependency_protocol(m.fullname))
                    ),
                    None,
                )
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
                return None

    def _is_dependency_protocol(self, name: str) -> bool:
        """A first-party Protocol: what an injected dependency is typed as (DI002). Its
        implementations are structural, often in a library, so they can't be the evidence."""
        facts = self.classes.get(name)
        return facts is not None and facts.is_protocol and self._is_first_party(facts)

    def _is_library_object(self, name: str) -> bool:
        """An object with behavior from outside the project.

        Third-party: an engine, a session factory, an SDK client. Standard library: only
        classes from effect modules (`random.Random`, `selectors.DefaultSelector`); other
        stdlib classes such as `CookieJar` and `StringIO` are data. A shared object (a lock,
        event or queue) isn't one: there is nothing in it to configure or fake.
        """
        facts = self.classes.get(name)
        if (
            facts is None
            or not facts.is_plain
            or self._is_first_party(facts)
            or self._declared_immutable(name)
            or any(a in SHARED_BY_DESIGN for a in facts.ancestors)
        ):
            return False
        if not facts.is_stdlib:
            return True
        skipped = self.not_resources | STDLIB_NOT_RESOURCES
        return not any(a in skipped for a in facts.ancestors) and any(
            is_within(facts.module, module) for module in EFFECT_MODULES
        )

    def is_mutable_container(self, t: TypeRef) -> bool:
        """A builtin or stdlib container that can be changed in place, or a `TypedDict`."""
        match t:
            case NamedT(fullname=name):
                facts = self.classes.get(name)
                return (
                    name in MUTABLE_CONTAINERS
                    or any(base in MUTABLE_CONTAINERS for base in self._mro(name))
                    or (facts is not None and facts.is_typed_dict)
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
        """A short, readable form of a type for messages, using alias names where written."""
        match t:
            case NamedT(alias=str() as alias) | UnionT(alias=str() as alias):
                return alias
            case (
                NamedT()
                | UnionT()
                | TupleT()
                | LiteralT()
                | CallableT()
                | TypeObjT()
                | NoneT()
                | TypeVarT()
                | AnyT()
                | UnknownT()
            ):
                return self._spell_out(t)

    def _spell_out(self, t: TypeRef) -> str:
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
                return self._spell_union(members)
            case LiteralT(fallback=name, value=value):
                return f"Literal[{_short(name)}]" if value is None else _literal((value,))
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

    def _spell_union(self, members: tuple[TypeRef, ...]) -> str:
        """`Literal['a', 'b', and 3 more] | None`: the literals together, first."""
        values = tuple(m.value for m in members if isinstance(m, LiteralT) and m.value)
        others = (self.describe(m) for m in members if not (isinstance(m, LiteralT) and m.value))
        return " | ".join((*((_literal(values),) if values else ()), *others))

    def _first_culprit(
        self, types: tuple[TypeRef, ...], seen: frozenset[str], *, ok: _Lenience
    ) -> _Culprit | None:
        for t in types:
            culprit = self._culprit(t, seen, ok=ok)
            if culprit is not None:
                return culprit
        return None

    def _culprit(self, t: TypeRef, seen: frozenset[str], *, ok: _Lenience) -> _Culprit | None:
        match t:
            case NoneT() | LiteralT() | CallableT() | TypeObjT() | TypeVarT() | AnyT() | UnknownT():
                return None
            case TupleT(items=items):
                return self._first_culprit(items, seen, ok=ok)
            case UnionT(members=members):
                return self._first_culprit(members, seen, ok=ok)
            case NamedT(fullname=name, args=args):
                if ok.read_only and name == "builtins.object":
                    return None  # nothing can be changed through `object` without narrowing
                if ok.framework and self.is_framework_global(t):
                    return None
                if name in IMMUTABLE_CONTAINERS or (ok.read_only and name in READ_ONLY_VIEWS):
                    return self._first_culprit(args, seen, ok=ok)
                if name in READ_ONLY_VIEWS:
                    return _Culprit(f"`{self.describe(t)}`", "is read-only, but not immutable")
                if name in IMMUTABLE_SCALARS or self._declared_immutable(name):
                    return None
                if self.is_mutable_container(t):
                    return _Culprit(f"`{self.describe(t)}`", "can be changed in place")
                return self._class_culprit(name, seen, ok=ok)

    def _class_culprit(self, name: str, seen: frozenset[str], *, ok: _Lenience) -> _Culprit | None:
        label = f"`{_short(name)}`"
        facts = self.classes.get(name)
        if name in seen or (facts is not None and (facts.is_enum or facts.is_exception)):
            return None
        if facts is None:
            return _Culprit(
                label, "is not known to be immutable; if it is, list it in `immutable_types`"
            )
        if facts.is_protocol:
            # First-party protocols describe values; stdlib ones (Iterator, ...) are state.
            return None if self._is_first_party(facts) else _Culprit(label, "holds state")
        if facts.is_newtype:
            base = facts.ancestors[1:2]
            return self._first_culprit(tuple(NamedT(b) for b in base), seen | {name}, ok=ok)
        if facts.frozen_record is True or facts.is_named_tuple:
            return self._field_culprit(facts, seen | {name}, ok=ok)
        if facts.is_model and facts.frozen_record is None:
            return None  # a pydantic config purist could not resolve
        if facts.frozen_record is False:
            return _Culprit(label, "is not frozen", unfrozen=name)
        if self._holds_no_state(facts):
            return self._implementer_culprit(name, seen | {name}, ok=ok)
        return _Culprit(label, "is not a frozen value class")

    def _holds_no_state(self, facts: ClassFacts) -> bool:
        """A first-party class that defines no variables, nor do its bases: nothing in it
        can change. Its bases are the project's, `object`, `ABC` or `Generic`."""
        bases = facts.ancestors[1:]
        return (
            self._is_first_party(facts)
            and not facts.has_state
            and not facts.has_unknown_base
            and all(
                base in STATELESS_BASES
                or (
                    (known := self.classes.get(base)) is not None
                    and self._is_first_party(known)
                    and not known.has_state
                )
                for base in bases
            )
        )

    def _implementer_culprit(
        self, name: str, seen: frozenset[str], *, ok: _Lenience
    ) -> _Culprit | None:
        """For a class without state: the first project subclass that isn't immutable. A
        subclass names its base, so an application has all of them; a library's users add
        more, and `.register` adds ones that don't name it, so there it is judged like a
        protocol: the classes implementing it are checked."""
        if not self.closed_world or name in self.open_classes:
            return None
        subclasses = sorted(
            sub
            for sub, facts in self.classes.items()
            if name in facts.ancestors[1:] and self._is_first_party(facts)
        )
        for sub in subclasses:
            culprit = self._class_culprit(sub, seen, ok=ok)
            if culprit is not None:
                return _Culprit(
                    f"`{_short(name)}`",
                    f"has a subclass {culprit.label} that {culprit.why}",
                    unfrozen=culprit.unfrozen,
                )
        return None

    def _field_culprit(
        self, facts: ClassFacts, seen: frozenset[str], *, ok: _Lenience
    ) -> _Culprit | None:
        """The innermost field that makes a frozen class mutable."""
        for field in facts.fields:
            inner = self._culprit(field.type, seen, ok=ok)
            if inner is None:
                continue
            if inner.is_field:  # a field deeper down says more
                return inner
            shown = self.describe(field.type)
            return _Culprit(
                f"`{_short(facts.fullname)}.{field.name}`",
                f"has type `{shown}`, which {inner.why}",
                is_field=True,
                unfrozen=inner.unfrozen,
            )
        return None

    def _effectively_final(self, facts: ClassFacts) -> bool:
        """First-party concrete classes can't be subclassed (SUM004), so they are closed. A
        library's users may subclass its classes, so there only `@final` closes one."""
        return (
            self.closed_world
            and self._is_first_party(facts)
            and not (facts.is_protocol or facts.is_abstract or facts.is_exception)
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


def with_reason(message: str, reason: str) -> str:
    """`message`, followed by the reason from `TypeJudge.mutable_reason` if it has one."""
    return f"{message}: {reason}" if reason else message


def _short(fullname: str) -> str:
    """The last part of a dotted name: `typing.Mapping` gives `Mapping`."""
    return fullname.rsplit(".", maxsplit=1)[-1]


SHOWN_LITERALS: Final = 3


def _literal(values: tuple[str, ...]) -> str:
    """`Literal['a', 'b', 'c', and 12 more]`."""
    shown = ", ".join(values[:SHOWN_LITERALS])
    more = f", and {len(values) - SHOWN_LITERALS} more" if len(values) > SHOWN_LITERALS else ""
    return f"Literal[{shown}{more}]"
