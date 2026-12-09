"""Suppression comments and the baseline."""

from purist.suppress.baseline import (
    FORMAT_VERSION,
    Entry,
    Located,
    Scope,
    entries,
    new_violations,
    render,
    update,
)
from purist.suppress.comments import SUPPRESSION_RULES, apply_suppressions, parse_suppressions
from purist.suppress.diff import ChangedLines, new_suppressions, only_changed, parse_unified_diff

__all__ = [
    "FORMAT_VERSION",
    "SUPPRESSION_RULES",
    "ChangedLines",
    "Entry",
    "Located",
    "Scope",
    "apply_suppressions",
    "entries",
    "new_suppressions",
    "new_violations",
    "only_changed",
    "parse_suppressions",
    "parse_unified_diff",
    "render",
    "update",
]
