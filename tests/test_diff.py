import dataclasses
import json
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Final, override

from purist.model.diagnostics import Diagnostic, Span
from purist.suppress.comments import Suppression
from purist.suppress.diff import new_suppressions, only_changed, parse_unified_diff
from tests.test_cli import run

DIFF: Final = """\
diff --git a/src/app/a.py b/src/app/a.py
index 1..2 100644
--- a/src/app/a.py
+++ b/src/app/a.py
@@ -3,0 +4,2 @@ def f():
+    x = 1
+    y = 2
@@ -10 +12 @@
-old
+new
diff --git a/gone.py b/gone.py
--- a/gone.py
+++ /dev/null
@@ -1,3 +0,0 @@
"""


def diagnostic(path: str, line: int) -> Diagnostic:
    return Diagnostic("EFF001", Span(path, line, 0, line, 1), "w", "y", "f")


class ParseDiffTest(unittest.TestCase):
    def test_parse_unified_diff_added_and_modified_lines(self) -> None:
        changed = parse_unified_diff(DIFF, frozenset({"src/app/new.py"}))
        self.assertEqual(changed.lines["src/app/a.py"], frozenset({4, 5, 12}))
        self.assertNotIn("gone.py", changed.lines)
        self.assertTrue(changed.touches("src/app/new.py", 99))
        self.assertFalse(changed.touches("src/app/a.py", 6))

    def test_only_changed_keeps_touched_lines(self) -> None:
        changed = parse_unified_diff(DIFF, frozenset())
        kept = only_changed(
            (diagnostic("src/app/a.py", 4), diagnostic("src/app/a.py", 6), diagnostic("b.py", 4)),
            changed,
        )
        self.assertEqual([(d.span.path, d.span.line) for d in kept], [("src/app/a.py", 4)])

    def test_only_changed_keeps_findings_whose_cause_changed(self) -> None:
        changed = parse_unified_diff(DIFF, frozenset())
        caused = dataclasses.replace(
            diagnostic("b.py", 1), related=(Span("src/app/a.py", 12, 0, 12, 1),)
        )
        unrelated = dataclasses.replace(
            diagnostic("b.py", 2), related=(Span("src/app/a.py", 6, 0, 6, 1),)
        )
        self.assertEqual(only_changed((caused, unrelated), changed), (caused,))

    def test_new_suppressions_beyond_budget_reported(self) -> None:
        changed = parse_unified_diff(DIFF, frozenset())
        suppressions = tuple(
            Suppression(Span("src/app/a.py", line, 0, line, 1), "EFF001", "r") for line in (4, 5, 6)
        )
        self.assertEqual(len(new_suppressions(suppressions, changed, budget=0)), 2)
        self.assertEqual(len(new_suppressions(suppressions, changed, budget=1)), 1)
        self.assertEqual(new_suppressions(suppressions, changed, budget=2), ())


BASE: Final = """
def total(xs: tuple[int, ...]) -> int:
    print(xs)
    return sum(xs)
"""
CHANGED: Final = """
def total(xs: tuple[int, ...]) -> int:
    print(xs)
    return sum(xs)


def label(x: int) -> str:
    print(x)  # purist: allow[EFF001] reason="debug"
    return str(x)


def name(x: int) -> str:
    print(x)
    return str(x)
"""


class DiffModeCliTest(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.project = Path(self.directory.name)
        (self.project / "pyproject.toml").write_text(
            '[tool.purist]\ncore = ["app"]\n', encoding="utf-8"
        )
        package = self.project / "src" / "app"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "calc.py").write_text(textwrap.dedent(BASE), encoding="utf-8")
        for args in (("init", "-q"), ("add", "."), ("commit", "-q", "-m", "base")):
            subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                cwd=self.project,
                check=True,
            )
        (package / "calc.py").write_text(textwrap.dedent(CHANGED), encoding="utf-8")

    @override
    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_check_diff_reports_only_new_lines_and_suppressions(self) -> None:
        result = run(self.project, "check", "--fast", "--diff", "HEAD", "--format", "json")
        found = sorted((item["rule"], item["line"]) for item in json.loads(result.stdout))
        self.assertEqual(found, [("EFF001", 13), ("SUP004", 8)])

    def test_check_diff_unknown_ref_exits_2(self) -> None:
        result = run(self.project, "check", "--fast", "--diff", "no-such-ref")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--diff no-such-ref", result.stderr)


if __name__ == "__main__":
    unittest.main()
