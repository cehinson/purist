"""Checks purist leaves to ruff and mypy, which make them already, the rules they
replaced, and what to tell a project whose configuration doesn't turn them on. Core."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, final


class Tool(Enum):
    """A tool purist leaves checks to."""

    RUFF = "ruff"
    MYPY = "mypy"


@final
@dataclass(frozen=True, slots=True)
class Handoff:
    """A check another tool makes, which purist leaves to it."""

    tool: Tool
    code: str
    """The tool's code for it: ruff's `BLE001`, or mypy's error code `exhaustive-match`."""
    catches: str
    """What it reports, to name it in a note."""
    replaces: tuple[str, ...]
    """The purist rules it replaced, wholly or in part."""


HANDOFFS: Final = (
    Handoff(Tool.RUFF, "BLE001", "catch-alls", ("ERR001", "ERR004")),
    Handoff(Tool.RUFF, "E722", "bare `except:`", ("ERR001", "ERR004")),
    Handoff(Tool.RUFF, "PLW0602", "`global`", ("EFF003",)),
    Handoff(Tool.RUFF, "PLW0603", "`global`", ("EFF003",)),
    Handoff(Tool.MYPY, "exhaustive-match", "matches that miss a case", ("SUM005",)),
    Handoff(Tool.MYPY, "abstract", "abstract classes created", ("INH006",)),
)
HANDED_OFF_RULES: Final = ("ERR001", "ERR004", "INH006")
"""Rules removed whole, since a tool's checks report all they did."""
HOW_TO_TURN_ON: Final = MappingProxyType(
    {
        Tool.RUFF: "`extend-select` in `[tool.ruff.lint]`",
        Tool.MYPY: "`enable_error_code` in `[tool.mypy]`",
    }
)
DEFAULT_RUFF_SELECT: Final = ("E4", "E7", "E9", "F")
"""What ruff selects when its configuration doesn't say."""


def _listed(items: Iterable[str]) -> str:
    """`a`, `a and b`, `a, b and c`, without repeats."""
    *rest, last = dict.fromkeys(items)
    return f"{', '.join(rest)} and {last}" if rest else last


def _reported_by(rule: str) -> str:
    """What now reports what `rule` did: "ruff's `BLE001` and `E722` report this"."""
    handoffs = tuple(h for h in HANDOFFS if rule in h.replaces)
    tools = _listed(h.tool.value for h in handoffs)
    many = len(handoffs) > 1
    codes = _listed(f"`{h.code}`" for h in handoffs)
    noun = {Tool.RUFF: "", Tool.MYPY: " error codes" if many else " error code"}
    named = f"{codes}{noun[handoffs[0].tool]}"
    return f"{tools}'s {named} {'report' if many else 'reports'} this instead"


REMOVED_RULES: Final = MappingProxyType(
    {
        "MYPY": "purist no longer reports mypy's own type errors; run mypy for those",
        **{rule: _reported_by(rule) for rule in HANDED_OFF_RULES},
    }
)
"""Rule IDs purist once had: why each is gone, and what reports it now."""


def removed_rule(rule_id: str) -> str | None:
    """Why `rule_id` is no longer a rule, or None if it never was one."""
    return REMOVED_RULES.get(rule_id.upper())


@final
@dataclass(frozen=True, slots=True)
class RuffSelection:
    """The rule selectors a ruff configuration gives (`ALL`, `PL`, `BLE001`)."""

    select: tuple[str, ...] = DEFAULT_RUFF_SELECT
    ignore: tuple[str, ...] = ()

    def enables(self, code: str) -> bool:
        """Whether ruff runs `code`. As in ruff, the most specific selector that matches
        it decides, and at the same specificity `ignore` wins."""
        specificity = {selector: rank for rank, selector in enumerate(_selectors(code))}
        decisions = [
            *((specificity[s], False) for s in self.select if s in specificity),
            *((specificity[s], True) for s in self.ignore if s in specificity),
        ]
        return bool(decisions) and not max(decisions)[1]

    def ignores(self, code: str) -> bool:
        """Whether a selector in `ignore` names `code`: a choice the project made."""
        return bool(frozenset(_selectors(code)) & frozenset(self.ignore))


@final
@dataclass(frozen=True, slots=True)
class NoRuffConfig:
    """No ruff configuration in the project."""


@final
@dataclass(frozen=True, slots=True)
class UnreadRuffConfig:
    """A ruff configuration purist can't follow: one that extends another file."""


type RuffConfig = RuffSelection | NoRuffConfig | UnreadRuffConfig


def _selectors(code: str) -> tuple[str, ...]:
    """The selectors that match `code`, least specific first: `ALL`, `PL`, `PLW`, `PLW0`,
    ..., `PLW0603`. A selector is the linter's prefix and then any part of the code, so `B`
    (bugbear) doesn't match `BLE001`; pylint's prefix is `PL`, before its category letter."""
    letters = code.rstrip("0123456789")
    linter = "PL" if letters.startswith("PL") else letters
    return ("ALL", *(code[:end] for end in range(len(linter), len(code) + 1)))


def ruff_note(config: RuffConfig) -> str | None:
    """What to tell a project whose ruff configuration never turns on a check purist leaves
    to ruff. None if it turns them all on, ignores the rest on purpose, or extends a file
    purist doesn't follow."""
    ruff = tuple(h for h in HANDOFFS if h.tool is Tool.RUFF)
    match config:
        case RuffSelection():
            off = (h for h in ruff if not config.enables(h.code) and not config.ignores(h.code))
            return handoff_note(tuple(off))
        case NoRuffConfig():
            return handoff_note(ruff, configured=False)
        case UnreadRuffConfig():
            return None


def handoff_note(missing: tuple[Handoff, ...], *, configured: bool = True) -> str | None:
    """One line naming the handed-off checks in `missing`, all of one tool, and how to turn
    them on; None if there are none."""
    if not missing:
        return None
    tool = missing[0].tool
    catches = _listed(h.catches for h in missing)
    codes = _listed(f"`{h.code}`" for h in missing)
    pronoun = "them" if len(missing) > 1 else "it"
    found = "its configuration here doesn't" if configured else "found no configuration to"
    return (
        f"purist leaves {catches} to {tool.value}, but {found} turn on {codes}: "
        f"add {pronoun} to {HOW_TO_TURN_ON[tool]}."
    )
