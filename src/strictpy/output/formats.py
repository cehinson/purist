"""Text, JSON, and SARIF output. Core."""

import json
from collections.abc import Mapping
from enum import Enum
from typing import Final

from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import RuleMeta

SARIF_SCHEMA: Final = "https://json.schemastore.org/sarif-2.1.0.json"


class Format(Enum):
    """Output formats for `strictpy check`."""

    TEXT = "text"
    JSON = "json"
    HOOK = "hook"
    SARIF = "sarif"


def render_sarif(
    diagnostics: tuple[Diagnostic, ...], rules: Mapping[str, RuleMeta], version: str
) -> str:
    """SARIF 2.1.0, for GitHub code scanning and other tools."""
    used = sorted({d.rule_id for d in diagnostics})
    descriptors = tuple(
        {
            "id": rule_id,
            "name": rule_id if meta is None else meta.title,
            "shortDescription": {"text": rule_id if meta is None else meta.title},
            "help": {"text": "" if meta is None else f"Why: {meta.why} Fix: {meta.fix}"},
        }
        for rule_id in used
        for meta in (rules.get(rule_id),)
    )
    results = tuple(
        {
            "ruleId": d.rule_id,
            "level": "error",
            "message": {"text": f"{d.what}. Why: {d.why} Fix: {d.fix}"},
            "locations": (
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": d.span.path, "uriBaseId": "%SRCROOT%"},
                        "region": {
                            "startLine": d.span.line,
                            "startColumn": d.span.col + 1,
                            "endLine": d.span.end_line,
                            "endColumn": d.span.end_col + 1,
                        },
                    }
                },
            ),
        }
        for d in diagnostics
    )
    document = {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": (
            {
                "tool": {"driver": {"name": "strictpy", "version": version, "rules": descriptors}},
                "results": results,
            },
        ),
    }
    return json.dumps(document, indent=2) + "\n"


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
            "fixable": d.autofix is not None,
        }
        for d in diagnostics
    )
    return json.dumps(items, indent=2) + "\n"


def summary(found: int, baselined: int, fixable: int = 0) -> str:
    """One line saying how the check went."""
    hidden = f" ({baselined} more in the baseline)" if baselined else ""
    if found == 0:
        return f"All checks passed.{hidden}\n"
    noun = "problem" if found == 1 else "problems"
    fixes = f" {fixable} fixable with `strictpy check --fix`." if fixable else ""
    return f"Found {found} {noun}.{hidden}{fixes}\n"


def render_rule(meta: RuleMeta) -> str:
    """The `strictpy explain` text for one rule."""
    zones = ", ".join(sorted(zone.value for zone in meta.zones)) + (
        "" if meta.in_tests else " (not in tests)"
    )
    opt_in = f'  off by default: turn on with `enable = ["{meta.id}"]`\n' if meta.opt_in else ""
    return (
        f"{meta.id}  {meta.title}\n"
        f"{opt_in}"
        f"  zones: {zones}\n"
        f"  level: {meta.level.value}\n"
        f"  why:   {meta.why}\n"
        f"  fix:   {meta.fix}\n"
    )


def render_rule_list(metas: tuple[RuleMeta, ...]) -> str:
    """One line per rule, for `strictpy rules`."""
    return "".join(f"{meta.id}  {meta.title}\n" for meta in metas)
