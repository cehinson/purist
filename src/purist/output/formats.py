"""Text, JSON, and SARIF output. Core."""

import json
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Final, assert_never, final

from purist.model.diagnostics import Diagnostic, Span
from purist.model.examples import EXAMPLES
from purist.model.rules import MYPY_RULE_ID, MYPY_TITLE, Level, RuleMeta
from purist.suppress.baseline import Located

SARIF_SCHEMA: Final = "https://json.schemastore.org/sarif-2.1.0.json"


class Format(Enum):
    """Output formats for `purist check`."""

    TEXT = "text"
    """Each finding with its code underlined, the fix, and the rule's why once per run."""
    CONCISE = "concise"
    """One line per finding, for scripts and editors."""
    JSON = "json"
    HOOK = "hook"
    SARIF = "sarif"


@final
@dataclass(frozen=True, slots=True)
class Style:
    """How text output looks: ANSI color, or plain."""

    color: bool = False

    def paint(self, text: str, code: str) -> str:
        """`text` in the ANSI style `code`, when color is on."""
        return f"\033[{code}m{text}\033[0m" if self.color else text


PLAIN: Final = Style()
BOLD: Final = "1"
RED: Final = "1;31"
CYAN: Final = "36"
BLUE: Final = "1;34"
FIXABLE: Final = "[*]"
"""Marks a finding that `purist check --fix` fixes, as ruff does."""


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
    places = {
        span: {
            "physicalLocation": {
                "artifactLocation": {"uri": span.path, "uriBaseId": "%SRCROOT%"},
                "region": {
                    "startLine": span.line,
                    "startColumn": span.col + 1,
                    "endLine": span.end_line,
                    "endColumn": span.end_col + 1,
                },
            }
        }
        for d in diagnostics
        for span in (d.span, *d.related)
    }
    results = tuple(
        {
            "ruleId": d.rule_id,
            "level": "error",
            "message": {"text": _sentence(d)},
            "locations": (places[d.span],),
            **({"relatedLocations": tuple(places[s] for s in d.related)} if d.related else {}),
        }
        for d in diagnostics
    )
    document = {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": (
            {
                "tool": {"driver": {"name": "purist", "version": version, "rules": descriptors}},
                "results": results,
            },
        ),
    }
    return json.dumps(document, indent=2) + "\n"


def render_text(found: tuple[Located, ...], style: Style = PLAIN) -> str:
    """Each finding: its location and message, the code underlined, and the fix. A rule's
    why is shown the first time it comes up, since it is the same every time after."""
    seen: set[tuple[str, str]] = set()
    blocks: list[str] = []
    for diagnostic, line_text in found:
        why = (diagnostic.rule_id, diagnostic.why)
        blocks.append(_block(diagnostic, line_text, style, show_why=why not in seen))
        seen.add(why)
    return "".join(blocks)


def render_concise(diagnostics: tuple[Diagnostic, ...], style: Style = PLAIN) -> str:
    """One line per finding: `path:line:col: RULE message`."""
    return "".join(f"{_headline(d, style)}\n" for d in diagnostics)


def _headline(diagnostic: Diagnostic, style: Style) -> str:
    span = diagnostic.span
    where = style.paint(f"{span.path}:{span.line}:{span.col + 1}:", BOLD)
    rule = style.paint(diagnostic.rule_id, RED)
    fixable = f"{style.paint(FIXABLE, CYAN)} " if diagnostic.autofix is not None else ""
    return f"{where} {rule} {fixable}{diagnostic.what}"


def _block(diagnostic: Diagnostic, line_text: str, style: Style, *, show_why: bool) -> str:
    number = str(diagnostic.span.line)
    gutter = " " * len(number)
    bar = style.paint("|", BLUE)
    equals = style.paint("=", BLUE)
    lines = [_headline(diagnostic, style)]
    if line_text.strip():
        underline = style.paint(_underline(diagnostic.span, line_text), RED)
        lines.extend(
            (
                f"{gutter} {bar}",
                f"{style.paint(number, BLUE)} {bar} {line_text.rstrip()}",
                f"{gutter} {bar} {underline}",
            )
        )
    lines.extend(
        f"{gutter} {equals} note: see {span.path}:{span.line}" for span in diagnostic.related
    )
    if show_why and diagnostic.why:
        lines.append(f"{gutter} {equals} why: {diagnostic.why}")
    if diagnostic.fix:
        lines.append(f"{gutter} {equals} fix: {diagnostic.fix}")
    return "\n".join(lines) + "\n\n"


def _underline(span: Span, line_text: str) -> str:
    """Carets under the span on its first line. Columns are UTF-8 byte offsets; a span
    over several lines is underlined to the end of the first."""
    encoded = line_text.encode()
    start = len(encoded[: span.col].decode(errors="ignore"))
    stop = (
        len(encoded[: span.end_col].decode(errors="ignore"))
        if span.end_line == span.line
        else len(line_text.rstrip())
    )
    indent = "".join(c if c == "\t" else " " for c in line_text[:start])
    return indent + "^" * max(stop - start, 1)


def _sentence(diagnostic: Diagnostic) -> str:
    """The finding as one sentence, for formats with a single message field."""
    parts = (
        diagnostic.what,
        *((f"Why: {diagnostic.why}",) if diagnostic.why else ()),
        *((f"Fix: {diagnostic.fix}",) if diagnostic.fix else ()),
    )
    return ". ".join(parts)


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
            "related": tuple({"path": s.path, "line": s.line} for s in d.related),
        }
        for d in diagnostics
    )
    return json.dumps(items, indent=2) + "\n"


def render_rule(meta: RuleMeta) -> str:
    """The `purist explain` text for one rule: where it applies, what it needs, why it
    exists, how to fix it, and an example."""
    zones = ", ".join(sorted(zone.value for zone in meta.zones)) + (
        "" if meta.in_tests else " (not in tests)"
    )
    opt_in = f'Off by default: turn it on with `enable = ["{meta.id}"]`.\n' if meta.opt_in else ""
    example = EXAMPLES.get(meta.id)
    shown = "" if example is None else "\nExample:\n\n" + textwrap.indent(example, "    ")
    return (
        f"{meta.id}  {meta.title}\n\n"
        f"{opt_in}"
        f"Applies to: {zones}\n"
        f"Needs: {_needs(meta.level)}\n\n"
        f"Why: {meta.why}\n"
        f"Fix: {meta.fix}\n"
        f"{shown}"
    )


def _needs(level: Level) -> str:
    match level:
        case Level.SYNTAX:
            return "the code only; runs with --fast"
        case Level.TYPED:
            return "types from mypy; skipped by --fast"
        case Level.GRAPH:
            return "types from mypy and the call graph; skipped by --fast"
        case _:
            assert_never(level)


def render_rule_list(metas: tuple[RuleMeta, ...]) -> str:
    """One line per rule, for `purist rules`, then mypy's type errors."""
    rules = "".join(f"{meta.id}  {meta.title}\n" for meta in metas)
    return f"{rules}{MYPY_RULE_ID}  {MYPY_TITLE} (when the project configures mypy)\n"
