"""What a run says besides its findings: the summary and the coverage note."""

import unittest
from typing import Final

from purist.catalog import RULES_BY_ID
from purist.model.diagnostics import Autofix, Diagnostic, Edit, Span
from purist.output.notes import Coverage, coverage_note, incomplete_note, root_note, summary

FIX: Final = Autofix((Edit(Span("a.py", 1, 0, 1, 0), "x"),), frozenset())


def _found(rule: str, path: str, *, fixable: bool = False) -> Diagnostic:
    span = Span(path, 1, 0, 1, 1)
    return Diagnostic(rule, span, "what", "why", "fix", autofix=FIX if fixable else None)


class SummaryTest(unittest.TestCase):
    def test_clean(self) -> None:
        self.assertEqual(summary((), RULES_BY_ID), "All checks passed.\n")
        self.assertEqual(
            summary((), RULES_BY_ID, baselined=3), "All checks passed. (3 more in the baseline)\n"
        )

    def test_few_findings_one_line(self) -> None:
        one = (_found("EFF001", "a.py", fixable=True),)
        self.assertEqual(
            summary(one, RULES_BY_ID),
            "Found 1 problem. [*] 1 fixable with `purist check --fix`.\n",
        )
        two = (_found("EFF001", "a.py"), _found("EFF001", "b.py"))
        self.assertEqual(summary(two, RULES_BY_ID), "Found 2 problems in 2 files.\n")

    def test_after_fix_says_what_was_fixed_and_what_remains(self) -> None:
        fixed = (_found("MOD002", "a.py"), _found("SUP001", "b.py"), _found("MOD002", "b.py"))
        self.assertEqual(
            summary((_found("EFF001", "a.py"),), RULES_BY_ID, fixed=fixed),
            "Fixed 3 problems in 2 files: MOD002 (2), SUP001 (1). 1 problem remains.\n",
        )
        self.assertEqual(
            summary((), RULES_BY_ID, fixed=fixed[:1]),
            "Fixed 1 problem in 1 file: MOD002 (1). All checks passed.\n",
        )

    def test_fix_with_nothing_fixable(self) -> None:
        two = (_found("EFF001", "a.py"), _found("EFF001", "b.py"))
        self.assertEqual(
            summary(two, RULES_BY_ID, fixed=()),
            "Found 2 problems in 2 files. None can be fixed automatically.\n",
        )
        self.assertEqual(summary((), RULES_BY_ID, fixed=()), "All checks passed.\n")

    def test_root_note_names_the_module_most_services_are_built_in(self) -> None:
        modules = {"app/wiring.py": "app.wiring", "app/cli.py": "app.cli"}
        found = (
            *(_found("DI001", "app/wiring.py") for _ in range(3)),
            _found("DI001", "app/cli.py"),
        )
        note = root_note(found, modules)
        self.assertTrue(note.startswith("3 of 4 DI001 findings are in app.wiring."), note)
        self.assertIn('set `composition_root = ["app.wiring"]`', note)
        self.assertIn('`kind = "library"`', note)

    def test_root_note_without_one_likely_module(self) -> None:
        spread = (_found("DI001", "a.py"), _found("DI001", "b.py"), _found("DI001", "c.py"))
        note = root_note(spread, {"a.py": "a", "b.py": "b", "c.py": "c"})
        self.assertTrue(note.startswith("No `composition_root` is set"), note)
        self.assertEqual(root_note((_found("EFF001", "a.py"),), {"a.py": "a"}), "")

    def test_table_by_rule_with_clusters(self) -> None:
        found = (
            *(_found("MOD002", f"src/m{i}.py", fixable=True) for i in range(30)),
            *(_found("MOD003", f"tests/data/s{i}/x.py") for i in range(24)),
            *(_found("MOD003", "src/a.py") for _ in range(6)),
            _found("EFF001", "src/a.py", fixable=True),
            _found("EFF001", "src/b.py"),
            _found("XYZ999", "src/a.py"),
        )
        text = summary(found, RULES_BY_ID, baselined=None)
        lines = text.splitlines()
        self.assertRegex(
            lines[0], r"^  MOD002      30  Module-level constants are Final +all fixable$"
        )
        self.assertRegex(lines[1], r"^  MOD003      30  .+  24 in tests/data/$")
        self.assertRegex(lines[2], r"^  EFF001       2  .+  1 fixable$")
        self.assertEqual(lines[3], "  XYZ999       1")
        self.assertEqual(lines[4], "")
        self.assertEqual(  # the count comes after the table, where people read last
            lines[5], "Found 63 problems in 56 files. [*] 31 fixable with `purist check --fix`."
        )
        self.assertIn("set `baseline` in [tool.purist] and run `purist baseline`", text)
        self.assertNotIn("purist baseline", summary(found, RULES_BY_ID))


class CoverageNoteTest(unittest.TestCase):
    def test_nothing_worth_saying(self) -> None:
        self.assertEqual(coverage_note(Coverage(0.04)), "")
        self.assertEqual(coverage_note(Coverage(None)), "")

    def test_share_and_packages(self) -> None:
        names = tuple(f"p{i}" for i in range(10))
        note = coverage_note(Coverage(0.25, names, ("lib",)))
        self.assertEqual(
            note,
            "purist: types for 75% of calls. mypy can't find 10 imported packages: p0, p1, "
            "p2, p3, p4, p5, p6, p7, …. 1 package installed without type information: lib "
            "(add their stubs, `types-...`). Install the project's dependencies in its "
            "environment (or point `--python` at one that has them) to check the rest.\n",
        )

    def test_incomplete_note_closes_the_run(self) -> None:
        self.assertEqual(incomplete_note(Coverage(0.01)), "")
        self.assertEqual(
            incomplete_note(Coverage(0.18, ("fastapi", "httpx"), ("yaml",))),
            "Results may be incomplete (types for 82% of calls, mypy can't find 2 "
            "packages, 1 package without types). Install the project's dependencies in "
            "its environment to check everything.\n",
        )

    def test_incomplete_note_with_only_a_low_share(self) -> None:
        self.assertEqual(
            incomplete_note(Coverage(0.3)),
            "Results may be incomplete (types for 70% of calls). Install the project's "
            "dependencies in its environment to check everything.\n",
        )

    def test_low_share_still_names_packages(self) -> None:
        note = coverage_note(Coverage(0.01, ("a",)))
        self.assertNotIn("% of calls", note)
        self.assertIn("mypy can't find 1 imported package: a.", note)
        stubs = coverage_note(Coverage(None, (), ("b", "c")))
        self.assertEqual(
            stubs,
            "purist: 2 packages installed without type information: b, c (add their stubs, "
            "`types-...`). Install the project's dependencies in its environment (or point "
            "`--python` at one that has them) to check the rest.\n",
        )


if __name__ == "__main__":
    unittest.main()
