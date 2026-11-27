"""Rule metadata. Core."""

from dataclasses import dataclass
from enum import Enum
from typing import final

from strictpy.config.model import Zone


class Level(Enum):
    """What analysis a rule needs."""

    SYNTAX = "S"
    TYPED = "T"
    GRAPH = "G"


@final
@dataclass(frozen=True, slots=True)
class RuleMeta:
    """Static facts about a rule: where it applies and its default explanation."""

    id: str
    title: str
    zones: frozenset[Zone]
    level: Level
    why: str
    fix: str
