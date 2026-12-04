"""Test helpers: run syntax rules on inline sources marked with `# E: RULE` comments."""

import ast
import dataclasses
import re
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import MappingProxyType
from typing import Final

from purist.backends.mypy_backend import MypyBackend
from purist.check import Source, analyze_sources, check_sources
from purist.config.model import Config, Zone, zone_of
from purist.io.allowlist_file import allowlist_patterns, load_allowlist
from purist.model.diagnostics import Diagnostic
from purist.semantic.facts import TypeFacts
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext, build_context
from purist.syntax.engine import SyntaxRule, run_syntax_rules
from purist.syntax.index import EMPTY_INDEX, ProjectIndex

MARK: Final = re.compile(r"#\s*E:\s*([A-Z0-9, ]+)")

DEFAULT_CONFIG: Final = Config(
    core=("app.domain",),
    kernel=("app.numerics",),
    composition_root=("app.main",),
    core_tests=("tests/domain",),
)

MODULE_FOR_ZONE: Final = MappingProxyType(
    {
        Zone.CORE: "app.domain.mod",
        Zone.KERNEL: "app.numerics.mod",
        Zone.SHELL: "app.adapters.mod",
        Zone.ROOT: "app.main",
    }
)


def make_context(
    source: str,
    *,
    zone: Zone = Zone.CORE,
    module: str | None = None,
    is_package: bool = False,
    is_core_test: bool = False,
    config: Config = DEFAULT_CONFIG,
    index: ProjectIndex = EMPTY_INDEX,
    is_test: bool = False,
) -> FileContext:
    module_name = MODULE_FOR_ZONE[zone] if module is None else module
    actual_zone = zone_of(module_name, config)
    context = build_context(
        ast.parse(textwrap.dedent(source)),
        path="test.py",
        module=module_name,
        is_package=is_package,
        config=config,
        zone=actual_zone,
        is_core_test=is_core_test,
        index=index,
    )
    return dataclasses.replace(context, is_test=is_test)


def run(
    source: str,
    rules: tuple[SyntaxRule, ...],
    *,
    zone: Zone = Zone.CORE,
    module: str | None = None,
    is_package: bool = False,
    is_core_test: bool = False,
    is_test: bool = False,
    config: Config = DEFAULT_CONFIG,
) -> tuple[Diagnostic, ...]:
    ctx = make_context(
        source,
        zone=zone,
        module=module,
        is_package=is_package,
        is_core_test=is_core_test,
        is_test=is_test,
        config=config,
    )
    return run_syntax_rules(ctx, rules)


def expected_marks(source: str) -> tuple[tuple[int, str], ...]:
    marks: list[tuple[int, str]] = []
    for number, line in enumerate(textwrap.dedent(source).splitlines(), start=1):
        match = MARK.search(line)
        if match:
            marks.extend((number, code.strip()) for code in match.group(1).split(","))
    return tuple(sorted(marks))


def typed_source(
    source: str, *, module_name: str, is_test: bool, config: Config
) -> tuple[Source, TypeFacts]:
    """The source, and mypy's types for it: it is written into a temporary package."""
    text = textwrap.dedent(source)
    parts = module_name.split(".")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for depth in range(1, len(parts)):
            package = root.joinpath(*parts[:depth])
            package.mkdir(exist_ok=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
        file = root.joinpath(*parts).with_suffix(".py")
        file.write_text(text, encoding="utf-8")
        names = allowlist_patterns(config.pure_functions)
        facts = MypyBackend().analyze((file,), root, search_paths=(root,), names=names)
    source_file = Source(
        path="test.py",
        module=module_name,
        is_package=False,
        is_core_test=False,
        text=text,
        is_test=is_test,
    )
    return source_file, facts


def run_typed(
    source: str,
    rules: tuple[SyntaxRule, ...],
    *,
    zone: Zone = Zone.CORE,
    module: str | None = None,
    is_test: bool = False,
    config: Config = DEFAULT_CONFIG,
) -> tuple[Diagnostic, ...]:
    """Run rules with real mypy types."""
    module_name = MODULE_FOR_ZONE[zone] if module is None else module
    source_file, facts = typed_source(
        source, module_name=module_name, is_test=is_test, config=config
    )
    ids = frozenset(rule.meta.id for rule in rules)
    allowlist = load_allowlist(config.pure_functions, facts.canonical_names)
    found = check_sources((source_file,), config, facts, rules, allowlist)
    return tuple(d for d in found if d.rule_id in ids)


def typed_view(source: str, *, config: Config = DEFAULT_CONFIG) -> SemanticView:
    """The project facts a core file's rules see, with real mypy types."""
    source_file, facts = typed_source(
        source, module_name=MODULE_FOR_ZONE[Zone.CORE], is_test=False, config=config
    )
    allowlist = load_allowlist(config.pure_functions, facts.canonical_names)
    ((_, ctx),) = analyze_sources((source_file,), config, facts, allowlist).files
    assert ctx.semantic is not None
    return ctx.semantic


class RuleTestCase(unittest.TestCase):
    rules: tuple[SyntaxRule, ...] = ()

    def assert_marks(
        self,
        source: str,
        *,
        zone: Zone = Zone.CORE,
        module: str | None = None,
        is_package: bool = False,
        is_core_test: bool = False,
        is_test: bool = False,
        config: Config = DEFAULT_CONFIG,
    ) -> None:
        """The rules report exactly the `# E: RULE` marks in the source."""
        diagnostics = run(
            source,
            self.rules,
            zone=zone,
            module=module,
            is_package=is_package,
            is_core_test=is_core_test,
            is_test=is_test,
            config=config,
        )
        found = tuple(sorted((d.span.line, d.rule_id) for d in diagnostics))
        self.assertEqual(found, expected_marks(source))

    def assert_typed_marks(
        self,
        source: str,
        *,
        zone: Zone = Zone.CORE,
        module: str | None = None,
        is_test: bool = False,
        config: Config = DEFAULT_CONFIG,
    ) -> None:
        """Like `assert_marks`, but with mypy types available to the rules."""
        diagnostics = run_typed(
            source, self.rules, zone=zone, module=module, is_test=is_test, config=config
        )
        found = tuple(sorted((d.span.line, d.rule_id) for d in diagnostics))
        self.assertEqual(found, expected_marks(source))
