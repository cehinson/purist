import json
import tempfile
import unittest
from pathlib import Path

from purist.io.baseline_file import (
    BaselineError,
    Hashed,
    Listed,
    read_baseline,
    read_recorded,
    write_baseline,
)
from purist.model.diagnostics import Diagnostic, Span
from purist.suppress.baseline import (
    Entry,
    Scope,
    entries,
    fingerprints,
    new_violations,
    render,
    update,
)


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

    def test_unchecked_problems_are_kept_not_counted_as_fixed(self) -> None:
        a, typed = entries((located(1, "EFF001", "print(a)"), located(2, "MYPY", "x: int = ''")))
        existing = frozenset({a.fingerprint, typed.fingerprint, "fixed:0"})
        result = update((a,), existing, add=False, unchecked=(typed,))
        self.assertEqual((result.entries, result.removed, result.kept), ((a, typed), 1, 1))

    def test_unchecked_problem_found_again_is_not_kept_twice(self) -> None:
        (a,) = entries((located(1, "EFF001", "print(a)"),))
        result = update((a,), frozenset({a.fingerprint}), add=False, unchecked=(a,))
        self.assertEqual((result.entries, result.kept), ((a,), 0))

    def test_scope_covers_what_the_run_checked(self) -> None:
        syntax = Entry("EFF001", "a.py", "m", "s:0")
        typed = Entry("MYPY", "a.py", "m", "t:0")
        elsewhere = Entry("EFF001", "b.py", "m", "e:0")
        fast = Scope(frozenset({"MYPY"}), frozenset())
        self.assertEqual([fast.covers(e) for e in (syntax, typed, elsewhere)], [True, False, True])
        typed_a = Scope(frozenset({"MYPY"}), frozenset({"a.py"}))
        self.assertTrue(typed_a.covers(typed))
        some_paths = Scope(frozenset({"MYPY"}), frozenset({"a.py"}), frozenset({"a.py"}))
        self.assertFalse(some_paths.covers(elsewhere))
        project = Entry("CAS004", "a.py", "m", "p:0")
        partial = Scope(
            frozenset(), frozenset({"a.py"}), frozenset({"a.py"}), frozenset({"CAS004"})
        )
        whole = Scope(frozenset(), frozenset({"a.py"}), None, frozenset({"CAS004"}))
        self.assertEqual([partial.covers(project), whole.covers(project)], [False, True])
        self.assertTrue(partial.covers(syntax))
        self.assertTrue(typed_a.is_whole(["a.py"]))
        self.assertFalse(fast.is_whole(["a.py"]))
        self.assertFalse(some_paths.is_whole(["a.py"]))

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

    def test_read_recorded_keeps_each_problem_of_version_2(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            recorded = (Entry("MYPY", "a.py", "m", "x:0"),)
            write_baseline(path, recorded)
            self.assertEqual(read_recorded(path), Listed(recorded))
            path.write_text('{"version": 1, "fingerprints": ["x:0"]}', encoding="utf-8")
            self.assertEqual(read_recorded(path), Hashed(frozenset({"x:0"})))

    def test_version_2_problem_without_its_fields_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text('{"version": 2, "problems": [{"fingerprint": "x:0"}]}')
            error = read_recorded(path)
        self.assertIsInstance(error, BaselineError)
        self.assertIn("rule, path, message and fingerprint", str(error))

    def test_invalid_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "baseline.json"
            path.write_text('{"version": 99}', encoding="utf-8")
            self.assertIsInstance(read_baseline(path), BaselineError)


if __name__ == "__main__":
    unittest.main()
