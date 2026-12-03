"""Pairing mypy's expressions on lines with non-ASCII characters with `ast`'s."""

import ast
import unittest
from typing import Final

from purist.backends.columns import mypy_spans
from purist.model.lines import source_lines
from purist.semantic.facts import SpanKey


def _span(source: str, text: str, kind: type[ast.expr] = ast.expr) -> SpanKey:
    """The `ast` span of the first expression of `kind` written as `text`."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, kind) and ast.get_source_segment(source, node) == text:
            assert node.end_lineno is not None and node.end_col_offset is not None
            return (node.lineno, node.col_offset, node.end_lineno, node.end_col_offset)
    raise AssertionError(text)


CAFE: Final = 'b = "café" + str(n)\n'
# mypy's start for `str` is 2 * 13 (characters) - 14 (bytes) = 12; `n` is 2 * 17 - 18.
CAFE_MYPY: Final = (
    ((1, 12, 1, 15), "NameExpr"),
    ((1, 12, 1, 18), "CallExpr"),
    ((1, 16, 1, 17), "NameExpr"),
)


class MypySpansTest(unittest.TestCase):
    def test_all_ascii_needs_nothing(self) -> None:
        self.assertEqual(dict(mypy_spans("x = f(1)\n", [((1, 4, 1, 8), "CallExpr")])), {})

    def test_pairs_by_start_and_kind(self) -> None:
        spans = mypy_spans(CAFE, CAFE_MYPY)
        self.assertEqual(spans[(1, 12, 1, 15)], _span(CAFE, "str"))
        self.assertEqual(spans[(1, 12, 1, 18)], _span(CAFE, "str(n)"))
        self.assertEqual(spans[(1, 16, 1, 17)], _span(CAFE, "n"))

    def test_wrong_end_columns_still_pair(self) -> None:
        spans = mypy_spans(CAFE, (((1, 12, 1, 15), "NameExpr"), ((1, 12, 1, 99), "CallExpr")))
        self.assertEqual(spans[(1, 12, 1, 99)], _span(CAFE, "str(n)"))

    def test_three_byte_characters_before(self) -> None:
        source = 'c = len("日本語") + t(x)\n'
        # `t` is character 17, byte 23: 2 * 17 - 23 = 11.
        spans = mypy_spans(source, (((1, 11, 1, 12), "NameExpr"), ((1, 11, 1, 15), "CallExpr")))
        self.assertEqual(spans[(1, 11, 1, 15)], _span(source, "t(x)"))

    def test_groups_that_do_not_line_up_are_dropped(self) -> None:
        cases = (
            (((1, 12, 1, 15), "StrExpr"), ((1, 12, 1, 18), "CallExpr")),  # kinds differ
            (((1, 12, 1, 18), "CallExpr"),),  # mypy has fewer
            (((1, 12, 1, 18), "NameExpr"), ((1, 12, 1, 18), "CallExpr")),  # same ends
        )
        for mypy in cases:
            self.assertEqual(dict(mypy_spans(CAFE, mypy)), {}, mypy)

    def test_unknown_kinds_are_dropped(self) -> None:
        self.assertEqual(dict(mypy_spans(CAFE, (((1, 16, 1, 17), "TempNode"),))), {})

    def test_none_and_true_are_names_to_mypy(self) -> None:
        source = '"é"; y = None\n'
        spans = mypy_spans(source, (((1, 8, 1, 12), "NameExpr"),))
        self.assertEqual(spans[(1, 8, 1, 12)], _span(source, "None"))

    def test_and_is_an_operator_to_mypy(self) -> None:
        source = '"é" or a\n'
        spans = mypy_spans(source, (((1, 0, 1, 7), "OpExpr"), ((1, 0, 1, 2), "StrExpr")))
        self.assertEqual(spans[(1, 0, 1, 7)], _span(source, '"é" or a'))
        self.assertEqual(spans[(1, 0, 1, 2)], _span(source, '"é"'))

    def test_multi_line_expression(self) -> None:
        source = 'v = f(\n    "→", 1)\n'
        spans = mypy_spans(source, (((1, 4, 1, 5), "NameExpr"), ((1, 4, 2, 9), "CallExpr")))
        self.assertEqual(spans[(1, 4, 2, 9)], _span(source, 'f(\n    "→", 1)'))
        self.assertNotIn((1, 4, 1, 5), spans)  # on an ASCII line: not asked about

    def test_unparsable_text_gives_nothing(self) -> None:
        self.assertEqual(dict(mypy_spans("def é(:\n", [((1, 4, 1, 5), "NameExpr")])), {})

    def test_source_lines_split_only_at_line_breaks(self) -> None:
        self.assertEqual(source_lines("a\r\nb\x0cc\rd\ne"), ("a", "b\x0cc", "d", "e"))


if __name__ == "__main__":
    unittest.main()
