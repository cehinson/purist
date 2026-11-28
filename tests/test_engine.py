import ast
import unittest
from typing import Final

from strictpy.config.model import ALL_ZONES, PURE_ZONES, Config, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule, parse_source
from tests.support import RuleTestCase, make_context

META: Final = RuleMeta(
    id="TST999",
    title="no global",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="why",
    fix="fix",
)


def _check(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    return (ctx.diagnostic(META, node, "global"),)


GLOBAL_RULE: Final = SyntaxRule(meta=META, node_types=(ast.Global,), check=_check)


class EngineTest(RuleTestCase):
    rules = (GLOBAL_RULE,)

    def test_reports_in_active_zone(self) -> None:
        self.assert_marks(
            """
            def f():
                global x  # E: TST999
            """,
            zone=Zone.CORE,
        )

    def test_skips_inactive_zone(self) -> None:
        self.assert_marks(
            """
            def f():
                global x
            """,
            zone=Zone.SHELL,
        )

    def test_disabled_rule_is_skipped(self) -> None:
        self.assert_marks(
            """
            def f():
                global x
            """,
            config=Config(core=("app.domain",), disable=frozenset({"TST999"})),
        )


EVERYWHERE: Final = RuleMeta(
    id="TST998", title="no global", zones=ALL_ZONES, level=Level.SYNTAX, why="why", fix="fix"
)


def _check_everywhere(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    return (ctx.diagnostic(EVERYWHERE, node, "global"),)


class MainGuardTest(RuleTestCase):
    rules = (
        GLOBAL_RULE,
        SyntaxRule(meta=EVERYWHERE, node_types=(ast.Global,), check=_check_everywhere),
    )

    def test_main_block_only_reports_rules_for_the_root(self) -> None:
        self.assert_marks(
            """
            global a  # E: TST998, TST999
            if __name__ == "__main__":
                global b  # E: TST998
                if True:
                    global c  # E: TST998
            else:
                global d  # E: TST998, TST999
            global e  # E: TST998, TST999
            """,
            zone=Zone.CORE,
        )

    def test_nested_main_check_is_not_an_entry_point(self) -> None:
        self.assert_marks(
            """
            def f():
                if __name__ == "__main__":
                    global x  # E: TST998, TST999
            """,
            zone=Zone.CORE,
        )


class ContextTest(unittest.TestCase):
    def test_qualified_name_through_imports(self) -> None:
        ctx = make_context(
            """
            import datetime as dt
            from os import path
            from datetime import datetime
            x = 1
            """
        )
        call = ast.parse("dt.date.today").body[0]
        assert isinstance(call, ast.Expr)
        self.assertEqual(ctx.qualified_name(call.value), "datetime.date.today")
        self.assertEqual(ctx.qualified_name(ast.Name("path")), "os.path")
        self.assertEqual(ctx.qualified_name(ast.Name("datetime")), "datetime.datetime")
        self.assertEqual(ctx.qualified_name(ast.Name("print")), "builtins.print")
        self.assertIsNone(ctx.qualified_name(ast.Name("x")))

    def test_relative_imports(self) -> None:
        ctx = make_context(
            "from ..io import files\nfrom . import sibling\n", module="app.domain.mod"
        )
        self.assertEqual(ctx.imports["files"], "app.io.files")
        self.assertEqual(ctx.imports["sibling"], "app.domain.sibling")

    def test_relative_import_from_package(self) -> None:
        ctx = make_context("from .sub import x\n", module="app.domain", is_package=True)
        self.assertEqual(ctx.imports["x"], "app.domain.sub.x")

    def test_module_level(self) -> None:
        ctx = make_context("X = 1\ndef f():\n    y = 2\n")
        assign_x, func = ctx.tree.body
        assert isinstance(func, ast.FunctionDef)
        self.assertTrue(ctx.is_module_level(assign_x))
        self.assertFalse(ctx.is_module_level(func.body[0]))


class ParseTest(unittest.TestCase):
    def test_syntax_error_becomes_diagnostic(self) -> None:
        result = parse_source("def (:\n", "bad.py")
        assert isinstance(result, Diagnostic)
        self.assertEqual(result.rule_id, "E999")
        self.assertEqual(result.span.line, 1)


if __name__ == "__main__":
    unittest.main()
