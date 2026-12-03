import json
import tempfile
import unittest
from pathlib import Path

from purist.io.baseline_file import BaselineError, read_baseline, write_baseline
from purist.model.diagnostics import Diagnostic, Span
from purist.suppress.baseline import Entry, entries, fingerprints, new_violations, render, update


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

    def test_new_baseline_takes_everything(self) -> None:
        current = entries((located(1, "EFF001", "print(x)"),))
        self.assertEqual(update(current, None, add=False).entries, current)

    def test_existing_baseline_drops_fixed_and_adds_new_only_when_asked(self) -> None:
        a, c = entries((located(1, "EFF001", "print(a)"), located(2, "EFF001", "print(c)")))
        existing = frozenset({a.fingerprint, "fixed:0"})
        kept = update((a, c), existing, add=False)
        self.assertEqual((kept.entries, kept.removed, kept.new), ((a,), 1, (c,)))
        added = update((a, c), existing, add=True)
        self.assertEqual((added.entries, added.removed, added.new), ((a, c), 1, (c,)))

    def test_render_lists_problems_by_file(self) -> None:
        b = Entry("EFF001", "b.py", "calls `print()`", "f2:0")
        a = Entry("MOD002", "a.py", "`X` is not `Final`", "f1:0")
        document = json.loads(render((b, a)))
        self.assertEqual(document["version"], 2)
        self.assertEqual([p["path"] for p in document["problems"]], ["a.py", "b.py"])
        self.assertEqual(
            document["problems"][0],
            {
                "rule": "MOD002",
                "path": "a.py",
                "message": "`X` is not `Final`",
                "fingerprint": "f1:0",
            },
        )


class BaselineFileTest(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            self.assertIsNone(read_baseline(path))
            recorded = (Entry("EFF001", "a.py", "m", "x:0"), Entry("EFF001", "a.py", "m", "y:0"))
            self.assertIsNone(write_baseline(path, recorded))
            self.assertEqual(read_baseline(path), frozenset({"x:0", "y:0"}))

    def test_reads_version_1(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text('{"version": 1, "fingerprints": ["x:0"]}', encoding="utf-8")
            self.assertEqual(read_baseline(path), frozenset({"x:0"}))

    def test_invalid_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text('{"version": 99}', encoding="utf-8")
            self.assertIsInstance(read_baseline(path), BaselineError)


if __name__ == "__main__":
    unittest.main()
