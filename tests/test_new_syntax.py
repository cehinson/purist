"""Syntax added in Python 3.12 to 3.15. strictpy parses with the Python it runs on, so each
test runs only on a Python that has the syntax; older ones report E999 with a hint."""

import sys
import unittest
from typing import Final

from strictpy.model.diagnostics import Diagnostic
from strictpy.syntax.engine import PARSE_ERROR_ID, parse_source
from strictpy.syntax.rules import ALL_RULES
from tests.support import RuleTestCase

ON_313: Final[bool] = sys.version_info >= (3, 13)
ON_314: Final[bool] = sys.version_info >= (3, 14)
ON_315: Final[bool] = sys.version_info >= (3, 15)


class NewSyntaxTest(RuleTestCase):
    rules = ALL_RULES

    def test_pep695_type_statement_is_a_type_alias(self) -> None:
        self.assert_marks(
            """
            type Pair[T] = tuple[T, T]

            def first[T](pair: Pair[T]) -> T:
                return pair[0]
            """
        )

    @unittest.skipUnless(ON_313, "type parameter defaults need Python 3.13")
    def test_pep696_type_parameter_defaults_parse(self) -> None:
        self.assert_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Box[T = int]:
                item: T
            """
        )

    @unittest.skipUnless(ON_314, "except without parentheses needs Python 3.14")
    def test_pep758_unparenthesized_except_catches_each_name(self) -> None:
        self.assert_marks(
            """
            def parse(text: str) -> int:
                try:
                    return int(text)
                except ValueError, Exception:  # E: ERR001
                    return 0
            """
        )

    @unittest.skipUnless(ON_314, "template strings need Python 3.14")
    def test_pep750_template_strings_are_checked_inside(self) -> None:
        self.assert_marks(
            """
            def greet(name: str) -> object:
                return t"hello {print(name)!r:>10}"  # E: EFF001
            """
        )

    @unittest.skipUnless(ON_315, "unpacking in comprehensions needs Python 3.15")
    def test_pep798_unpacking_comprehensions_build_mutable_values(self) -> None:
        self.assert_marks(
            """
            def flatten(rows: tuple[tuple[int, ...], ...]) -> list[int]:
                return [*row for row in rows]  # E: EFF005

            def merge(maps: tuple[dict[str, int], ...]) -> dict[str, int]:
                return {**m for m in maps}  # E: EFF005

            def chain(rows: tuple[tuple[int, ...], ...]) -> tuple[int, ...]:
                return tuple(*row for row in rows)
            """
        )

    @unittest.skipUnless(ON_315, "lazy imports need Python 3.15")
    def test_pep810_lazy_imports_are_imports(self) -> None:
        self.assert_marks(
            """
            lazy import os  # E: LAY003
            lazy from json import dumps
            """
        )

    @unittest.skipUnless(ON_315, "lazy imports and comprehension unpacking need Python 3.15")
    def test_python315_syntax_gets_types(self) -> None:
        self.assert_typed_marks(
            """
            lazy import json

            def flatten(rows: tuple[tuple[int, ...], ...]) -> list[int]:  # E: IMM004
                return [*row for row in rows]  # E: EFF005

            def dump(rows: tuple[int, ...]) -> str:
                return json.dumps(rows)
            """
        )


class OlderPythonTest(unittest.TestCase):
    @unittest.skipIf(ON_315, "this Python parses lazy imports")
    def test_parse_source_newer_syntax_explains_which_python_parses(self) -> None:
        result = parse_source("lazy import os\n", "new.py")
        assert isinstance(result, Diagnostic)
        self.assertEqual(result.rule_id, PARSE_ERROR_ID)
        self.assertIn("newer Python", result.fix)


if __name__ == "__main__":
    unittest.main()
