"""Rule metadata. Core."""

from dataclasses import dataclass
from enum import Enum
from typing import Final, final

from purist.config.model import Zone

MYPY_RULE_ID: Final = "MYPY"
"""The ID mypy's own type errors are reported under."""
MYPY_TITLE: Final = "Type errors from mypy"
MYPY_EXPLAINED: Final = f"""\
{MYPY_RULE_ID}  {MYPY_TITLE}

purist gets its types from mypy. When the project configures mypy (`mypy.ini`,
`.mypy.ini`, `[tool.mypy]` in pyproject.toml or `[mypy]` in setup.cfg), mypy's own type
errors are reported too, with the project's mypy settings. Without that configuration,
they aren't: the project may check types another way, or not at all.

Packages mypy can't find are named once, at the start of the run, not reported at each
import.

Turn it off with `disable = ["{MYPY_RULE_ID}"]`; `--fast` skips mypy altogether.
"""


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
    in_tests: bool = True
    """False for rules about object design that test code legitimately breaks: test doubles
    keep state and subclass real classes, tests wire concrete objects, and concurrency
    tests run effects on threads on purpose."""
    opt_in: bool = False
    """Off unless the project lists it in `enable`: rules that are right but report more
    than most projects will act on."""
