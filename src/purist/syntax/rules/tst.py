"""TST: tests of core code use plain values. Core."""

import ast
from typing import Final

from purist.config.model import ALL_ZONES, is_within
from purist.model.rules import Level, RuleMeta
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on
from purist.syntax.rules.lay import ImportNode, import_targets
from purist.syntax.scopes import parameters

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


def _check_mock_import(node: ImportNode, ctx: FileContext) -> Diagnostics:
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


def _check_mock_fixture(
    node: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext
) -> Diagnostics:
    if not ctx.is_core_test:
        return ()
    fixtures = tuple(param.arg for param in parameters(node) if param.arg in MOCK_FIXTURES)
    if not fixtures:
        return ()
    return (ctx.diagnostic(TST001, node, f"core test uses the `{fixtures[0]}` fixture"),)


RULES: Final = (
    on(TST001, ast.Import, _check_mock_import),
    on(TST001, ast.ImportFrom, _check_mock_import),
    on(TST001, ast.FunctionDef, _check_mock_fixture),
    on(TST001, ast.AsyncFunctionDef, _check_mock_fixture),
)
