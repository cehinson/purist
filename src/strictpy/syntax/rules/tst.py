"""TST: tests of core code use plain values. Core."""

import ast
from typing import Final

from strictpy.config.model import ALL_ZONES, is_within
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.patterns import parameters
from strictpy.syntax.rules.lay import import_targets

MOCK_MODULES: Final = frozenset({"unittest.mock", "mock", "pytest_mock"})
MOCK_FIXTURES: Final = frozenset({"mocker", "monkeypatch"})

TST001: Final = RuleMeta(
    id="TST001",
    title="No mocks in core tests",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="pure code needs only values; a mock means core has a hidden dependency.",
    fix="call the function with plain values and compare the result.",
)


def _check_mock_import(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not ctx.is_core_test:
        return ()
    hits = tuple(
        module
        for target in import_targets(node, ctx)
        for module in sorted(MOCK_MODULES)
        if is_within(target, module)
    )
    if not hits:
        return ()
    return (ctx.diagnostic(TST001, node, f"core test imports `{hits[0]}`"),)


def _check_mock_fixture(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if not ctx.is_core_test or not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return ()
    fixtures = tuple(param.arg for param in parameters(node) if param.arg in MOCK_FIXTURES)
    if not fixtures:
        return ()
    return (ctx.diagnostic(TST001, node, f"core test uses the `{fixtures[0]}` fixture"),)


RULES: Final = (
    SyntaxRule(meta=TST001, node_types=(ast.Import, ast.ImportFrom), check=_check_mock_import),
    SyntaxRule(
        meta=TST001, node_types=(ast.FunctionDef, ast.AsyncFunctionDef), check=_check_mock_fixture
    ),
)
