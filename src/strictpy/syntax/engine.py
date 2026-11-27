"""Run syntax rules over a file in a single tree walk. Core."""

import ast
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, final

from strictpy.model.diagnostics import Diagnostic, Span, sort_key
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext

type Check = Callable[[ast.AST, FileContext], tuple[Diagnostic, ...]]


@final
@dataclass(frozen=True, slots=True)
class SyntaxRule:
    """A rule that inspects nodes of the given types and returns diagnostics."""

    meta: RuleMeta
    node_types: tuple[type[ast.AST], ...]
    check: Check


PARSE_ERROR_ID: Final = "E999"


def parse_source(source: str, path: str) -> ast.Module | Diagnostic:
    """Parse a file, or return a diagnostic for its syntax error."""
    try:
        return ast.parse(source, filename=path)
    except SyntaxError as error:
        line = error.lineno or 1
        col = max((error.offset or 1) - 1, 0)
        return Diagnostic(
            rule_id=PARSE_ERROR_ID,
            span=Span(path=path, line=line, col=col, end_line=line, end_col=col),
            what=f"syntax error: {error.msg}",
            why="strictpy can only check files that parse.",
            fix="fix the syntax error.",
        )


def active_rules(ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> tuple[SyntaxRule, ...]:
    """Rules that apply to this file's zone, are not disabled, and have the types they need."""
    has_types = ctx.semantic is not None
    return tuple(
        rule
        for rule in rules
        if ctx.zone in rule.meta.zones
        and rule.meta.id not in ctx.config.disable
        and (has_types or rule.meta.level is Level.SYNTAX)
    )


def run_syntax_rules(ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> tuple[Diagnostic, ...]:
    """Walk the tree once, giving each node only to the rules registered for its type."""
    active = active_rules(ctx, rules)
    node_types = frozenset(node_type for rule in active for node_type in rule.node_types)
    by_type = {
        node_type: tuple(rule for rule in active if node_type in rule.node_types)
        for node_type in node_types
    }
    found: list[Diagnostic] = []
    for node in ast.walk(ctx.tree):
        for rule in by_type.get(type(node), ()):
            found.extend(rule.check(node, ctx))
    unique = {(d.rule_id, d.span.line, d.span.col): d for d in found}
    return tuple(sorted(unique.values(), key=sort_key))
