"""Per-line suppressions: `# purist: allow[RULE] reason="..."`. Core."""

import dataclasses
import re
import tokenize
from dataclasses import dataclass
from typing import Final, final

from purist.config import ALL_ZONES, removed_rule
from purist.model import Autofix, Diagnostic, Edit, Level, RuleMeta, Span, sort_key, split_lines

MARKER: Final = re.compile(r"purist\s*:")
SUPPRESSION: Final = re.compile(
    r"purist:\s*allow\[(?P<rule>[A-Z]{2,4}\d{3})\]\s+reason=\"(?P<reason>[^\"]*\S[^\"]*)\""
)
OPENING: Final = re.compile(r"\s*#\s*$")
"""The `#` that starts the suppression, at the end of what comes before it."""

SUP001: Final = RuleMeta(
    id="SUP001",
    title="Suppressions name one rule and give a reason",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a suppression without a reason can't be reviewed.",
    fix='write it as `# purist: allow[RULE] reason="why this is safe"`.',
)
SUP002: Final = RuleMeta(
    id="SUP002",
    title="Unknown rule IDs are errors",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a suppression for a rule that doesn't exist does nothing.",
    fix="fix the rule ID (run `purist rules` to list them).",
)
REMOVED_FIX: Final = (
    "delete the suppression. Where ruff or mypy now reports the problem, suppress it there "
    "(`# noqa: BLE001`, `# type: ignore[abstract]`)."
)
"""SUP002's fix for a suppression of a rule purist removed."""
SUP003: Final = RuleMeta(
    id="SUP003",
    title="Unused suppressions are errors",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a suppression that no longer matches anything hides future problems on that line.",
    fix="remove the suppression.",
)
SUP004: Final = RuleMeta(
    id="SUP004",
    title="Diff mode allows no new suppressions",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="relaxing a rule is a human decision, not something a change should slip in.",
    fix="fix the problem; or change the zone, `pure_functions`, or baseline in review.",
)
SUPPRESSION_RULES: Final = (SUP001, SUP002, SUP003, SUP004)


@final
@dataclass(frozen=True, slots=True)
class Suppression:
    """A well-formed suppression comment."""

    span: Span
    rule_id: str
    reason: str
    removal: Edit | None = None
    """Deletes the suppression and nothing else; None if other text follows it in the
    comment, or comes before it without a `#` of its own."""


@final
@dataclass(frozen=True, slots=True)
class ParsedComments:
    """Suppressions in one file, plus diagnostics for malformed ones."""

    suppressions: tuple[Suppression, ...]
    malformed: tuple[Diagnostic, ...]


def parse_suppressions(source: str, path: str) -> ParsedComments:
    """Find all `purist:` comments in a file."""
    lines = iter(split_lines(source))
    try:
        comments = tuple(
            token
            for token in tokenize.generate_tokens(lambda: next(lines, ""))
            if token.type == tokenize.COMMENT and MARKER.search(token.string)
        )
    except tokenize.TokenError:
        return ParsedComments((), ())
    suppressions: list[Suppression] = []
    malformed: list[Diagnostic] = []
    for token in comments:
        (line, col), (end_line, end_col) = token.start, token.end
        span = Span(path=path, line=line, col=col, end_line=end_line, end_col=end_col)
        match = SUPPRESSION.search(token.string)
        if match is None:
            malformed.append(_diagnostic(SUP001, span, "malformed suppression comment"))
        else:
            removal = _removal(token, match.span(), path)
            suppressions.append(
                Suppression(span, match.group("rule"), match.group("reason"), removal)
            )
    return ParsedComments(tuple(suppressions), tuple(malformed))


def _removal(token: tokenize.TokenInfo, found: tuple[int, int], path: str) -> Edit | None:
    """`x = 1  # purist: ...` to `x = 1`; `x = 1  # noqa: E501  # purist: ...` to
    `x = 1  # noqa: E501`; a comment alone on its line goes with the line. `found` is where
    the suppression is in the comment."""
    comment = token.string
    opening = OPENING.search(comment[: found[0]])
    if comment[found[1] :].strip() or opening is None:
        return None
    (line, col), (_, end_col) = token.start, token.end

    def byte_col(chars: int) -> int:  # tokenize counts characters; edits count bytes
        return len(token.line[:chars].encode("utf-8"))

    if opening.start() > 0:  # other text in the comment stays
        start = byte_col(col + opening.start())
    elif token.line[:col].strip():  # code before the comment stays
        start = byte_col(len(token.line[:col].rstrip()))
    else:
        return Edit(Span(path, line, 0, line + 1, 0), "")
    return Edit(Span(path, line, start, line, byte_col(end_col)), "")


def apply_suppressions(
    diagnostics: tuple[Diagnostic, ...],
    parsed: ParsedComments,
    known_ids: frozenset[str],
    unchecked: frozenset[str] = frozenset(),
) -> tuple[Diagnostic, ...]:
    """Drop suppressed diagnostics; report malformed, unknown, and unused suppressions.
    One for a rule in `unchecked` (not run on this file) is never reported unused."""
    active = {(s.span.line, s.rule_id) for s in parsed.suppressions if s.rule_id in known_ids}
    kept = tuple(d for d in diagnostics if (d.span.line, d.rule_id) not in active)
    used = {(d.span.line, d.rule_id) for d in diagnostics} & active
    unknown = tuple(_unknown(s) for s in parsed.suppressions if s.rule_id not in known_ids)
    unused = tuple(
        _diagnostic(
            SUP003,
            s.span,
            f"`{s.rule_id}` is not reported on this line",
            None if s.removal is None else Autofix((s.removal,)),
        )
        for s in parsed.suppressions
        if s.rule_id in known_ids
        and s.rule_id not in unchecked
        and (s.span.line, s.rule_id) not in used
    )
    return tuple(sorted((*kept, *parsed.malformed, *unknown, *unused), key=sort_key))


def _unknown(suppression: Suppression) -> Diagnostic:
    """SUP002 for a suppression of a rule purist doesn't have. One purist removed says
    what reports the problem now, and `--fix` deletes it."""
    rule_id = suppression.rule_id
    removed = removed_rule(rule_id)
    if removed is None:
        return _diagnostic(SUP002, suppression.span, f"suppression names unknown rule `{rule_id}`")
    autofix = None if suppression.removal is None else Autofix((suppression.removal,))
    found = _diagnostic(
        SUP002, suppression.span, f"`{rule_id}` is no longer a purist rule: {removed}", autofix
    )
    return dataclasses.replace(found, fix=REMOVED_FIX)


def _diagnostic(
    meta: RuleMeta, span: Span, what: str, autofix: Autofix | None = None
) -> Diagnostic:
    return Diagnostic(
        rule_id=meta.id, span=span, what=what, why=meta.why, fix=meta.fix, autofix=autofix
    )
