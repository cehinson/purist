"""Test helpers: run syntax rules on inline sources marked with `# E: RULE` comments."""

import ast
import re
import textwrap
import unittest

from strictpy.config.model import Config, Zone, zone_of
from strictpy.model.diagnostics import Diagnostic
from strictpy.syntax.context import FileContext, build_context
from strictpy.syntax.engine import SyntaxRule, run_syntax_rules
from strictpy.syntax.index import EMPTY_INDEX, ProjectIndex

MARK = re.compile(r"#\s*E:\s*([A-Z0-9, ]+)")

DEFAULT_CONFIG = Config(
    core=("app.domain",),
    kernel=("app.numerics",),
    composition_root=("app.main",),
    core_tests=("tests/domain",),
)

MODULE_FOR_ZONE = {
    Zone.CORE: "app.domain.mod",
    Zone.KERNEL: "app.numerics.mod",
    Zone.SHELL: "app.adapters.mod",
    Zone.ROOT: "app.main",
}


def make_context(
    source: str,
    *,
    zone: Zone = Zone.CORE,
    module: str | None = None,
    is_package: bool = False,
    is_core_test: bool = False,
    config: Config = DEFAULT_CONFIG,
    index: ProjectIndex = EMPTY_INDEX,
) -> FileContext:
    module_name = MODULE_FOR_ZONE[zone] if module is None else module
    actual_zone = zone_of(module_name, config)
    return build_context(
        ast.parse(textwrap.dedent(source)),
        path="test.py",
        module=module_name,
        is_package=is_package,
        config=config,
        zone=actual_zone,
        is_core_test=is_core_test,
        index=index,
    )


def run(
    source: str,
    rules: tuple[SyntaxRule, ...],
    *,
    zone: Zone = Zone.CORE,
    module: str | None = None,
    is_package: bool = False,
    is_core_test: bool = False,
    config: Config = DEFAULT_CONFIG,
) -> tuple[Diagnostic, ...]:
    ctx = make_context(
        source,
        zone=zone,
        module=module,
        is_package=is_package,
        is_core_test=is_core_test,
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
            config=config,
        )
        found = tuple(sorted((d.span.line, d.rule_id) for d in diagnostics))
        self.assertEqual(found, expected_marks(source))
