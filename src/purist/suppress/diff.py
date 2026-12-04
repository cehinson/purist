"""Diff mode: report only what a change touched. Core."""

import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.model.diagnostics import Diagnostic
from purist.suppress.comments import SUP004, Suppression

FILE_HEADER: Final = re.compile(r"^\+\+\+ (?:b/)?(?P<path>.+)$")
HUNK_HEADER: Final = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


@final
@dataclass(frozen=True, slots=True)
class ChangedLines:
    """Lines added or changed per file, plus files that are new as a whole."""

    lines: MappingProxyType[str, frozenset[int]]
    new_files: frozenset[str]

    def touches(self, path: str, line: int) -> bool:
        """True if the change added or modified this line."""
        return path in self.new_files or line in self.lines.get(path, frozenset())


def parse_unified_diff(text: str, new_files: frozenset[str]) -> ChangedLines:
    """Changed lines from `git diff --unified=0` output."""
    found: dict[str, set[int]] = {}
    current: str | None = None
    for line in text.splitlines():
        header = FILE_HEADER.match(line)
        if header is not None:
            path = header.group("path")
            current = None if path == "/dev/null" else path
            continue
        hunk = HUNK_HEADER.match(line)
        if hunk is None or current is None:
            continue
        start = int(hunk.group("start"))
        count = 1 if hunk.group("count") is None else int(hunk.group("count"))
        found.setdefault(current, set()).update(range(start, start + count))
    return ChangedLines(
        lines=MappingProxyType({path: frozenset(lines) for path, lines in found.items()}),
        new_files=new_files,
    )


def only_changed(
    diagnostics: tuple[Diagnostic, ...], changed: ChangedLines
) -> tuple[Diagnostic, ...]:
    """Diagnostics on lines the change touched, or about a place it touched: a value set
    in one file can make a finding in another."""
    return tuple(
        d for d in diagnostics if any(changed.touches(s.path, s.line) for s in (d.span, *d.related))
    )


def new_suppressions(
    suppressions: tuple[Suppression, ...], changed: ChangedLines, budget: int
) -> tuple[Diagnostic, ...]:
    """SUP004 for suppressions the change adds beyond the budget."""
    added = tuple(s for s in suppressions if changed.touches(s.span.path, s.span.line))
    return tuple(
        Diagnostic(
            rule_id=SUP004.id,
            span=s.span,
            what=f"this change adds a suppression of `{s.rule_id}` "
            f"({len(added)} added, budget {budget})",
            why=SUP004.why,
            fix=SUP004.fix,
        )
        for s in added[budget:]
    )
