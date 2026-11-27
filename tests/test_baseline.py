import tempfile
import unittest
from pathlib import Path

from strictpy.io.baseline_file import BaselineError, read_baseline, write_baseline
from strictpy.model.diagnostics import Diagnostic, Span
from strictpy.suppress.baseline import fingerprints, new_violations, shrink


def located(line: int, rule_id: str, text: str, path: str = "a.py") -> tuple[Diagnostic, str]:
    return (Diagnostic(rule_id, Span(path, line, 0, line, 1), "w", "y", "f"), text)


class FingerprintTest(unittest.TestCase):
    def test_line_numbers_do_not_matter(self) -> None:
        before = fingerprints((located(3, "EFF001", "print(x)"),))
        after = fingerprints((located(40, "EFF001", "    print(x)  "),))
        self.assertEqual(before, after)

    def test_rule_path_and_text_matter(self) -> None:
        base = fingerprints((located(1, "EFF001", "print(x)"),))
        self.assertNotEqual(base, fingerprints((located(1, "EFF003", "print(x)"),)))
        self.assertNotEqual(base, fingerprints((located(1, "EFF001", "print(y)"),)))
        self.assertNotEqual(base, fingerprints((located(1, "EFF001", "print(x)", "b.py"),)))

    def test_identical_lines_get_distinct_fingerprints(self) -> None:
        both = fingerprints((located(1, "EFF001", "print(x)"), located(9, "EFF001", "print(x)")))
        self.assertEqual(len(set(both)), 2)

    def test_new_violations_skip_baselined_ones(self) -> None:
        old = (located(1, "EFF001", "print(x)"),)
        now = (*old, located(2, "EFF001", "print(y)"))
        found = new_violations(now, frozenset(fingerprints(old)))
        self.assertEqual(tuple(d.span.line for d in found), (2,))

    def test_baseline_only_shrinks(self) -> None:
        self.assertEqual(shrink(frozenset({"a", "b"}), None), frozenset({"a", "b"}))
        self.assertEqual(shrink(frozenset({"a", "c"}), frozenset({"a", "b"})), frozenset({"a"}))


class BaselineFileTest(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            self.assertIsNone(read_baseline(path))
            self.assertIsNone(write_baseline(path, frozenset({"x:0", "y:0"})))
            self.assertEqual(read_baseline(path), frozenset({"x:0", "y:0"}))

    def test_invalid_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text('{"version": 99}', encoding="utf-8")
            self.assertIsInstance(read_baseline(path), BaselineError)


if __name__ == "__main__":
    unittest.main()
