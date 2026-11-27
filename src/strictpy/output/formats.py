"""Text and JSON output. Core."""

import json
from enum import Enum

from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import RuleMeta


class Format(Enum):
    """Output formats for `strictpy check`."""

    TEXT = "text"
    JSON = "json"
    HOOK = "hook"


def render_text(diagnostics: tuple[Diagnostic, ...]) -> str:
    """Human-readable diagnostics: location, rule, what, why, and fix."""
    return "".join(
        f"{d.span.path}:{d.span.line}:{d.span.col + 1}  {d.rule_id}  {d.what}\n"
        f"  why:  {d.why}\n"
        f"  fix:  {d.fix}\n\n"
        for d in diagnostics
    )


def render_json(diagnostics: tuple[Diagnostic, ...]) -> str:
    """Machine-readable diagnostics."""
    items = tuple(
        {
            "rule": d.rule_id,
            "path": d.span.path,
            "line": d.span.line,
            "column": d.span.col + 1,
            "end_line": d.span.end_line,
            "end_column": d.span.end_col + 1,
            "message": d.what,
            "why": d.why,
            "fix": d.fix,
        }
        for d in diagnostics
    )
    return json.dumps(items, indent=2) + "\n"


def summary(found: int, baselined: int) -> str:
    """One line saying how the check went."""
    hidden = f" ({baselined} more in the baseline)" if baselined else ""
    if found == 0:
        return f"All checks passed.{hidden}\n"
    noun = "problem" if found == 1 else "problems"
    return f"Found {found} {noun}.{hidden}\n"


def render_rule(meta: RuleMeta) -> str:
    """The `strictpy explain` text for one rule."""
    zones = ", ".join(sorted(zone.value for zone in meta.zones))
    return (
        f"{meta.id}  {meta.title}\n"
        f"  zones: {zones}\n"
        f"  level: {meta.level.value}\n"
        f"  why:   {meta.why}\n"
        f"  fix:   {meta.fix}\n"
    )


def render_rule_list(metas: tuple[RuleMeta, ...]) -> str:
    """One line per rule, for `strictpy rules`."""
    return "".join(f"{meta.id}  {meta.title}\n" for meta in metas)
