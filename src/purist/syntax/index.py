"""Project-wide facts gathered in a first pass over all files. Core."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, final


class Kind(Enum):
    """What a class is, as far as syntax can tell."""

    FROZEN_VALUE = "frozen value class"
    MUTABLE_RECORD = "non-frozen dataclass or model"
    ENUM = "enum"
    NAMED_TUPLE = "named tuple"
    TYPED_DICT = "typed dict"
    PROTOCOL = "protocol"
    EXCEPTION = "exception"
    PLAIN = "plain class"
    UNKNOWN = "class with unknown bases"


@final
@dataclass(frozen=True, slots=True)
class ClassEntry:
    """A module-level class defined in the project."""

    qualname: str
    kind: Kind
    is_interface: bool
    """An ABC with an abstract method and no state (see `classes.is_interface`)."""
    bases: tuple[str, ...] = ()
    """Full names of the direct bases."""
    holds_state: bool = False
    """It defines variables, in its body or on `self` (see `classes.holds_state`)."""
    abc_marked: bool = False
    """`ABC`, `ABCMeta` or `Protocol` among its own bases or metaclass."""
    is_record: bool = False
    """A dataclass or attrs class: its decorator writes `__init__` from its fields."""
    init_sets: frozenset[str] = frozenset()
    """What its own `__init__` sets on `self`, or for a dataclass, its fields."""
    class_names: frozenset[str] = frozenset()
    """Names its body assigns: class attributes, which are also each instance's default."""
    reads: tuple[tuple[str, frozenset[str]], ...] = ()
    """Each method it defines, with the attributes of `self` the method reads."""
    logic_methods: frozenset[str] = frozenset()
    """Methods with logic a subclass could replace (see `classes.logic_methods`)."""

    @property
    def subclassable(self) -> bool:
        """Whether other classes may inherit from this one: anything but a plain class
        that holds state, unless it is an interface."""
        return self.is_interface or not (self.kind is Kind.PLAIN and self.holds_state)

    def stateful_base(self, index: ProjectIndex) -> ClassEntry | None:
        """This class, or the nearest project class it inherits from, that may not be
        subclassed: where a subclass would inherit mutable state."""
        seen: set[str] = set()
        pending = [self.qualname]
        while pending:
            entry = index.classes.get(pending.pop(0))
            if entry is None or entry.qualname in seen:
                continue
            if not entry.subclassable:
                return entry
            seen.add(entry.qualname)
            pending.extend(entry.bases)
        return None


@final
@dataclass(frozen=True, slots=True)
class PackageEntry:
    """What a package's `__init__` offers: the names it imports from the package's
    modules, and the names its `__all__` lists, if it has one."""

    name: str
    sources: MappingProxyType[str, str]
    """Each name the `__init__` imports, and the module it imports it from."""
    exports: frozenset[str] | None = None
    """The names `__all__` lists, or None without a literal `__all__`."""


@final
@dataclass(frozen=True, slots=True)
class ProjectIndex:
    """Classes defined across the files being checked, by qualified name."""

    classes: MappingProxyType[str, ClassEntry]
    frozen_configs: MappingProxyType[str, bool] = MappingProxyType({})
    """Module-level pydantic config constants, by full name: whether they set frozen=True."""
    registered: frozenset[str] = frozenset()
    """Project classes some code calls `.register(...)` on: ABCs with virtual subclasses,
    so their subclasses can't all be found."""
    packages: MappingProxyType[str, PackageEntry] = MappingProxyType({})
    """The project's packages, by name, with what their `__init__` offers."""
    uses: frozenset[tuple[str, str]] = frozenset()
    """`(module, name)` for each name of a module that some other module uses."""
    written: frozenset[str] = frozenset()
    """Attribute names the project assigns or its protocols declare (see `writes`)."""

    def merged(self, entries: Iterable[ClassEntry]) -> ProjectIndex:
        """A new index with `entries` added."""
        return build_index(
            (*self.classes.values(), *entries),
            self.frozen_configs.items(),
            self.registered,
            self.packages.values(),
            self.uses,
            self.written,
        )


def build_index(  # noqa: PLR0913, PLR0917
    entries: Iterable[ClassEntry],
    configs: Iterable[tuple[str, bool]] = (),
    registered: Iterable[str] = (),
    packages: Iterable[PackageEntry] = (),
    uses: Iterable[tuple[str, str]] = (),
    written: Iterable[str] = (),
) -> ProjectIndex:
    """An index of the given class entries, pydantic config constants, the names
    `.register` is called on (kept when they are classes of the index), packages,
    the names modules use of each other, and the attribute names that are written."""
    classes = MappingProxyType({entry.qualname: entry for entry in entries})
    return ProjectIndex(
        classes,
        MappingProxyType(dict(configs)),
        frozenset(name for name in registered if name in classes),
        MappingProxyType({package.name: package for package in packages}),
        frozenset(uses),
        frozenset(written),
    )


EMPTY_INDEX: Final = build_index(())
