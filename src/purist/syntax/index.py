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
    PROTOCOL = "protocol"
    EXCEPTION = "exception"
    PLAIN = "plain class"
    UNKNOWN = "class with unknown bases"


SUBCLASSABLE: Final = frozenset({Kind.PROTOCOL, Kind.EXCEPTION, Kind.ENUM, Kind.UNKNOWN})


@final
@dataclass(frozen=True, slots=True)
class ClassEntry:
    """A module-level class defined in the project."""

    qualname: str
    kind: Kind
    is_interface: bool
    """An ABC whose methods are all abstract."""

    @property
    def subclassable(self) -> bool:
        """Whether other classes may inherit from this one."""
        return self.is_interface or self.kind in SUBCLASSABLE


@final
@dataclass(frozen=True, slots=True)
class ProjectIndex:
    """Classes defined across the files being checked, by qualified name."""

    classes: MappingProxyType[str, ClassEntry]
    frozen_configs: MappingProxyType[str, bool] = MappingProxyType({})
    """Module-level pydantic config constants, by full name: whether they set frozen=True."""

    def merged(self, entries: Iterable[ClassEntry]) -> ProjectIndex:
        """A new index with `entries` added."""
        return build_index((*self.classes.values(), *entries), self.frozen_configs.items())


def build_index(
    entries: Iterable[ClassEntry], configs: Iterable[tuple[str, bool]] = ()
) -> ProjectIndex:
    """An index of the given class entries and pydantic config constants."""
    return ProjectIndex(
        MappingProxyType({entry.qualname: entry for entry in entries}),
        MappingProxyType(dict(configs)),
    )


EMPTY_INDEX: Final = build_index(())
