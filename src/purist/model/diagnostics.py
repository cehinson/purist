"""Diagnostics: what a rule reports. Core."""

from dataclasses import dataclass
from typing import final


@final
@dataclass(frozen=True, slots=True, order=True)
class Span:
    """A source range. Lines are 1-based, columns are 0-based (as in `ast`)."""

    path: str
    line: int
    col: int
    end_line: int
    end_col: int


@final
@dataclass(frozen=True, slots=True, order=True)
class Edit:
    """Replace `span` with `text`. Columns are UTF-8 byte offsets, as in `ast`.

    An empty span inserts. A span starting past the last line appends.
    """

    span: Span
    text: str


@final
@dataclass(frozen=True, slots=True)
class Autofix:
    """Edits that fix a diagnostic, and the names they need imported (`typing.Final`)."""

    edits: tuple[Edit, ...]
    imports: frozenset[str] = frozenset()


@final
@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One rule violation, with what is wrong, why it matters, and how to fix it."""

    rule_id: str
    span: Span
    what: str
    why: str
    """Empty for another tool's findings (mypy's), which carry no explanation."""
    fix: str
    autofix: Autofix | None = None
    """A safe, mechanical fix that `purist check --fix` applies."""
    cause: str | None = None
    """What this finding reports, when other findings can follow from it: IMM002 sets the
    full name of the class that is not frozen."""
    follows: str | None = None
    """The `cause` this finding follows from. When that finding is reported too, this one
    is dropped: fixing the cause fixes both (`root_causes`)."""
    related: tuple[Span, ...] = ()
    """Other places the finding is about: where a value is set. `--diff` keeps a finding
    when any of them changed."""
    distinct: str | None = None
    """Tells apart findings of one rule at one place, which are otherwise one: each
    missing combination of a decision is its own finding, so a baseline entry for one
    doesn't hide a new one."""


def unreachable_cause(span: Span) -> str:
    """The cause of a finding about code that never runs, starting at `span`'s line:
    mypy's `warn_unreachable` and CAS001 report the same branch."""
    return f"unreachable:{span.path}:{span.line}"


def root_causes(diagnostics: tuple[Diagnostic, ...]) -> tuple[Diagnostic, ...]:
    """The diagnostics without those that follow from another one being reported. A
    parameter typed with a class that is not frozen is reported at the class, not at every
    use of it."""
    reported = frozenset(d.cause for d in diagnostics if d.cause is not None)
    return tuple(d for d in diagnostics if d.follows not in reported)


def sort_key(diagnostic: Diagnostic) -> tuple[Span, str]:
    """Order diagnostics by position, then rule ID."""
    return (diagnostic.span, diagnostic.rule_id)
