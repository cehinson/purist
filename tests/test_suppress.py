import textwrap
import unittest
from typing import Final

from purist.model import Diagnostic, Span
from purist.suppress import apply_suppressions, parse_suppressions

KNOWN: Final = frozenset({"EFF001", "MOD002"})


def diagnostic(line: int, rule_id: str) -> Diagnostic:
    return Diagnostic(rule_id, Span("f.py", line, 0, line, 1), "what", "why", "fix")


def outcome(source: str, diagnostics: tuple[Diagnostic, ...]) -> tuple[tuple[int, str], ...]:
    text = textwrap.dedent(source)
    result = apply_suppressions(diagnostics, parse_suppressions(text, "f.py"), KNOWN)
    return tuple((d.span.line, d.rule_id) for d in result)


class SuppressionTest(unittest.TestCase):
    def test_suppresses_matching_rule_on_its_line(self) -> None:
        source = 'print(1)  # purist: allow[EFF001] reason="debug entry point"\n'
        self.assertEqual(outcome(source, (diagnostic(1, "EFF001"),)), ())

    def test_other_rules_and_lines_are_kept(self) -> None:
        source = """
            x = 1  # purist: allow[EFF001] reason="r"
            y = 2
            """
        found = outcome(
            source, (diagnostic(2, "EFF001"), diagnostic(2, "MOD002"), diagnostic(3, "MOD002"))
        )
        self.assertEqual(found, ((2, "MOD002"), (3, "MOD002")))

    def test_text_the_tokenizer_rejects_has_no_suppressions(self) -> None:
        # An unclosed bracket: the file doesn't parse, so nothing is reported to suppress.
        source = 'x = (  # purist: allow[EFF001] reason="r"\n'
        parsed = parse_suppressions(source, "f.py")
        self.assertEqual((parsed.suppressions, parsed.malformed), ((), ()))

    def test_missing_reason_is_malformed(self) -> None:
        source = "x = 1  # purist: allow[EFF001]\n"
        self.assertEqual(
            outcome(source, (diagnostic(1, "EFF001"),)), ((1, "EFF001"), (1, "SUP001"))
        )

    def test_empty_reason_is_malformed(self) -> None:
        source = 'x = 1  # purist: allow[EFF001] reason=" "\n'
        self.assertEqual(outcome(source, ()), ((1, "SUP001"),))

    def test_unknown_rule(self) -> None:
        source = 'x = 1  # purist: allow[XYZ999] reason="r"\n'
        self.assertEqual(outcome(source, ()), ((1, "SUP002"),))

    def test_unused_suppression(self) -> None:
        source = 'x = 1  # purist: allow[EFF001] reason="r"\n'
        self.assertEqual(outcome(source, ()), ((1, "SUP003"),))

    def test_ordinary_comments_are_ignored(self) -> None:
        source = "x = 1  # a normal comment about purist\n"
        self.assertEqual(outcome(source, ()), ())


if __name__ == "__main__":
    unittest.main()
