"""Check a set of source files. Core: sources in, diagnostics out."""

import ast
import dataclasses
from dataclasses import dataclass
from typing import final

from strictpy.catalog import KNOWN_IDS
from strictpy.config.model import Config, zone_of
from strictpy.model.diagnostics import Diagnostic, sort_key
from strictpy.suppress.baseline import Located
from strictpy.suppress.comments import apply_suppressions, parse_suppressions
from strictpy.syntax.classes import class_entries
from strictpy.syntax.context import FileContext, build_context
from strictpy.syntax.engine import SyntaxRule, parse_source, run_syntax_rules
from strictpy.syntax.index import build_index
from strictpy.syntax.rules import ALL_RULES


@final
@dataclass(frozen=True, slots=True)
class Source:
    """One file to check."""

    path: str
    """Path relative to the project root, as shown in diagnostics."""
    module: str
    is_package: bool
    is_core_test: bool
    text: str


def check_sources(
    sources: tuple[Source, ...],
    config: Config,
    rules: tuple[SyntaxRule, ...] = ALL_RULES,
) -> tuple[Diagnostic, ...]:
    """All diagnostics for the given files, after suppressions."""
    parsed = tuple((source, parse_source(source.text, source.path)) for source in sources)
    failures = tuple(result for _, result in parsed if isinstance(result, Diagnostic))
    contexts = tuple(
        (source, _context(source, tree, config))
        for source, tree in parsed
        if isinstance(tree, ast.Module)
    )
    index = build_index(entry for _, ctx in contexts for entry in class_entries(ctx))
    found = tuple(
        diagnostic
        for source, ctx in contexts
        for diagnostic in apply_suppressions(
            run_syntax_rules(dataclasses.replace(ctx, index=index), rules),
            parse_suppressions(source.text, source.path),
            KNOWN_IDS,
        )
        if diagnostic.rule_id not in config.disable
    )
    return tuple(sorted((*failures, *found), key=sort_key))


def with_line_text(
    diagnostics: tuple[Diagnostic, ...], sources: tuple[Source, ...]
) -> tuple[Located, ...]:
    """Pair each diagnostic with its source line, for baseline fingerprints."""
    lines = {source.path: source.text.splitlines() for source in sources}
    return tuple(
        (diagnostic, _line(lines.get(diagnostic.span.path, ()), diagnostic.span.line))
        for diagnostic in diagnostics
    )


def _line(lines: list[str] | tuple[()], number: int) -> str:
    return lines[number - 1] if 0 < number <= len(lines) else ""


def _context(source: Source, tree: ast.Module, config: Config) -> FileContext:
    return build_context(
        tree,
        path=source.path,
        module=source.module,
        is_package=source.is_package,
        config=config,
        zone=zone_of(source.module, config),
        is_core_test=source.is_core_test,
    )
