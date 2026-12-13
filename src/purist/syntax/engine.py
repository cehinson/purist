"""Run syntax rules over a file in a single tree walk. Core."""

import ast
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, final

from purist.config import Zone
from purist.model import Diagnostic, Level, RuleMeta, Span, sort_key
from purist.semantic import PurityTable, SemanticView
from purist.syntax.context import FileContext, main_guard_lines

type Check = Callable[[ast.AST, FileContext], tuple[Diagnostic, ...]]


@final
@dataclass(frozen=True, slots=True)
class SyntaxRule:
    """A rule that inspects nodes of the given types and returns diagnostics."""

    meta: RuleMeta
    node_types: tuple[type[ast.AST], ...]
    check: Check
    follows_calls: bool = False
    """Its verdict follows calls into other files, through the purity verdicts: a run on
    some paths sees only some of that code."""


type Diagnostics = tuple[Diagnostic, ...]


def on[N: ast.AST](
    meta: RuleMeta, node_type: type[N], check: Callable[[N, FileContext], Diagnostics]
) -> SyntaxRule:
    """A rule for one node type. `check` receives exactly that type."""

    def dispatch(node: ast.AST, ctx: FileContext) -> Diagnostics:
        return check(node, ctx) if isinstance(node, node_type) else ()

    return SyntaxRule(meta=meta, node_types=(node_type,), check=dispatch)


def on_typed[N: ast.AST](
    meta: RuleMeta,
    node_type: type[N],
    check: Callable[[N, FileContext, SemanticView], Diagnostics],
) -> SyntaxRule:
    """A type-tier rule. `check` also receives the file's types."""

    def dispatch(node: ast.AST, ctx: FileContext) -> Diagnostics:
        view = ctx.semantic
        if view is None or not isinstance(node, node_type):
            return ()
        return check(node, ctx, view)

    return SyntaxRule(meta=meta, node_types=(node_type,), check=dispatch)


def on_graph[N: ast.AST](
    meta: RuleMeta,
    node_type: type[N],
    check: Callable[[N, FileContext, SemanticView, PurityTable], Diagnostics],
) -> SyntaxRule:
    """A purity rule. `check` also receives the project's purity verdicts."""

    def dispatch(node: ast.AST, ctx: FileContext) -> Diagnostics:
        view = ctx.semantic
        purity = None if view is None else view.purity
        if view is None or purity is None or not isinstance(node, node_type):
            return ()
        return check(node, ctx, view, purity)

    return SyntaxRule(meta=meta, node_types=(node_type,), check=dispatch, follows_calls=True)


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
            why="purist can only check files that parse, and it parses with the Python it runs on.",
            fix="fix the syntax error; if the file uses syntax from a newer Python, run "
            "purist on that Python.",
        )


def active_rules(ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> tuple[SyntaxRule, ...]:
    """Rules that apply to this file's zone (and tests), are enabled, and have their types."""
    return tuple(rule for rule in rules if _applies(rule, ctx) and _can_run(rule, ctx))


def unchecked_rule_ids(ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> frozenset[str]:
    """Rules whose suppressions in this file can't be judged: those that apply to it but
    didn't run on it (turned off, without types, or needing the whole project), and, on a
    run on some paths, those whose verdict follows calls into other files. Code those
    files hold may be why a suppression is needed, though this run can't see it."""
    return frozenset(
        rule.meta.id
        for rule in rules
        if _applies(rule, ctx)
        and (not _can_run(rule, ctx) or (rule.follows_calls and not ctx.whole_project))
    )


def _applies(rule: SyntaxRule, ctx: FileContext) -> bool:
    return ctx.zone in rule.meta.zones and (rule.meta.in_tests or not ctx.is_test)


def _can_run(rule: SyntaxRule, ctx: FileContext) -> bool:
    return (
        rule.meta.id not in ctx.config.disable
        and (not rule.meta.opt_in or rule.meta.id in ctx.config.enable)
        and (ctx.semantic is not None or rule.meta.level is Level.SYNTAX)
        and (ctx.whole_project or not rule.meta.whole_project)
    )


def run_syntax_rules(ctx: FileContext, rules: tuple[SyntaxRule, ...]) -> tuple[Diagnostic, ...]:
    """Walk the tree once, giving each node only to the rules registered for its type.
    Inside a `__main__` block, only rules that apply to the composition root report."""
    active = active_rules(ctx, rules)
    node_types = frozenset(node_type for rule in active for node_type in rule.node_types)
    by_type = {
        node_type: tuple(rule for rule in active if node_type in rule.node_types)
        for node_type in node_types
    }
    entry_point = frozenset() if ctx.zone is Zone.ROOT else main_guard_lines(ctx.tree)
    found: list[Diagnostic] = []
    for node in ast.walk(ctx.tree):
        for rule in by_type.get(type(node), ()):
            found.extend(
                d
                for d in rule.check(node, ctx)
                if Zone.ROOT in rule.meta.zones or d.span.line not in entry_point
            )
    unique = {(d.rule_id, d.span.line, d.span.col, d.distinct): d for d in found}
    return tuple(sorted(unique.values(), key=sort_key))
