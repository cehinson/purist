import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Final, override

PYPROJECT: Final = """
[tool.mypy]

[tool.purist]
core = ["app.domain"]
composition_root = "app.main"
baseline = ".purist-baseline.json"
"""

CORE: Final = """
from typing import Final

LIMIT: Final = 3

def total(xs):
    print(xs)
    return sum(xs)
"""


def run(
    project: Path, *args: str, env: Mapping[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k not in {"NO_COLOR", "FORCE_COLOR"}}
    return subprocess.run(
        [sys.executable, "-m", "purist", *args],
        cwd=project,
        env={**clean, **(env or {})},
        capture_output=True,
        text=True,
        check=False,
    )


class CliTest(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.project = Path(self.directory.name)
        (self.project / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
        package = self.project / "src" / "app" / "domain"
        package.mkdir(parents=True)
        (self.project / "src" / "app" / "__init__.py").write_text("", encoding="utf-8")
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "pricing.py").write_text(textwrap.dedent(CORE), encoding="utf-8")

    @override
    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_check_reports_and_fails(self) -> None:
        result = run(self.project, "check")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("src/app/domain/pricing.py:7:5: EFF001", result.stdout)
        self.assertIn("7 |     print(xs)\n  |     ^^^^^^^^^\n", result.stdout)
        self.assertIn("Found 1 problem.", result.stdout)
        self.assertNotIn("\033[", result.stdout)  # not a terminal: no color

    def test_concise_format_one_line_per_problem(self) -> None:
        result = run(self.project, "check", "--fast", "--format", "concise")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            result.stdout,
            "src/app/domain/pricing.py:7:5: EFF001 core code calls `print()`\nFound 1 problem.\n",
        )

    def test_color_forced_on_and_no_color_wins(self) -> None:
        forced = run(self.project, "check", "--fast", env={"FORCE_COLOR": "1"})
        self.assertIn("\033[1;31mEFF001\033[0m", forced.stdout)
        both = run(self.project, "check", "--fast", env={"FORCE_COLOR": "1", "NO_COLOR": "1"})
        self.assertNotIn("\033[", both.stdout)

    def test_json_format(self) -> None:
        result = run(self.project, "check", "--format", "json")
        items = json.loads(result.stdout)
        self.assertEqual([item["rule"] for item in items], ["EFF001"])

    def test_check_sarif_format_lists_results_and_rules(self) -> None:
        result = run(self.project, "check", "--fast", "--format", "sarif")
        document = json.loads(result.stdout)
        self.assertEqual(document["version"], "2.1.0")
        run_ = document["runs"][0]
        self.assertEqual([r["ruleId"] for r in run_["results"]], ["EFF001"])
        self.assertEqual([r["id"] for r in run_["tool"]["driver"]["rules"]], ["EFF001"])
        region = run_["results"][0]["locations"][0]["physicalLocation"]["region"]
        self.assertEqual((region["startLine"], region["startColumn"]), (7, 5))

    def test_hook_format_exits_2_on_stderr(self) -> None:
        result = run(self.project, "check", "--format", "hook")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("EFF001", result.stderr)

    def test_baseline_hides_known_problems(self) -> None:
        self.assertEqual(run(self.project, "baseline").returncode, 0)
        result = run(self.project, "check")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("1 more in the baseline", result.stdout)
        self.assertEqual(run(self.project, "check", "--no-baseline").returncode, 1)

    def test_check_type_error_reported_unless_fast(self) -> None:
        shell = self.project / "src" / "app" / "adapters.py"
        shell.write_text("def count() -> int:\n    return 'x'\n", encoding="utf-8")
        full = run(self.project, "check", "--format", "json")
        self.assertIn("MYPY", [item["rule"] for item in json.loads(full.stdout)], full.stderr)
        fast = run(self.project, "check", "--fast", "--format", "json")
        self.assertNotIn("MYPY", [item["rule"] for item in json.loads(fast.stdout)])

    def test_check_type_errors_only_when_the_project_configures_mypy(self) -> None:
        shell = self.project / "src" / "app" / "adapters.py"
        shell.write_text("import no_such_pkg_q\n\ndef count() -> int:\n    return 'x'\n")
        configured = run(self.project, "check", "--format", "json")
        rules = [(item["rule"], item["message"]) for item in json.loads(configured.stdout)]
        self.assertIn("MYPY", [rule for rule, _ in rules], configured.stderr)
        self.assertFalse([m for _, m in rules if "import-not-found" in m])  # named in the note
        self.assertIn("no_such_pkg_q", configured.stderr)
        self.assertIn("Results may be incomplete", configured.stderr)  # JSON: on stderr
        text = run(self.project, "check")
        self.assertIn("Results may be incomplete", text.stdout.splitlines()[-1])
        pyproject = self.project / "pyproject.toml"
        pyproject.write_text(PYPROJECT.replace("[tool.mypy]\n\n", ""), encoding="utf-8")
        plain = run(self.project, "check", "--format", "json")
        self.assertNotIn("MYPY", [item["rule"] for item in json.loads(plain.stdout)])

    def test_explain_mypy(self) -> None:
        result = run(self.project, "explain", "MYPY")
        self.assertEqual(result.returncode, 0)
        self.assertIn("When the project configures mypy", result.stdout.replace("\n", " "))

    def test_check_one_file_reads_the_rest_of_the_project_as_source(self) -> None:
        tests = self.project / "tests"
        tests.mkdir()
        (tests / "test_pricing.py").write_text(
            "from app.domain.pricing import LIMIT\n\nname: str = LIMIT\n", encoding="utf-8"
        )
        result = run(self.project, "check", "tests/test_pricing.py", "--format", "json")
        errors = [item for item in json.loads(result.stdout) if item["rule"] == "MYPY"]
        # LIMIT's type is known (no import-untyped), and nothing from pricing.py is reported.
        self.assertEqual([e["path"] for e in errors], ["tests/test_pricing.py"], result.stderr)
        self.assertIn("[assignment]", errors[0]["message"])

    def test_check_pure_functions_by_their_public_name(self) -> None:
        pyproject = self.project / "pyproject.toml"
        (self.project / "src" / "app" / "net.py").write_text(
            textwrap.dedent(
                """
                import socket

                class Port:
                    def __init__(self, number: int) -> None:
                        self.number = number

                    def network_order(self) -> int:
                        return socket.htons(self.number)

                def build() -> Port:
                    return Port(80)
                """
            ),
            encoding="utf-8",
        )
        before = run(self.project, "check", "src/app/net.py", "--format", "json")
        self.assertIn("DI001", [item["rule"] for item in json.loads(before.stdout)])
        pyproject.write_text(PYPROJECT + 'pure_functions = ["socket.htons"]\n', encoding="utf-8")
        after = run(self.project, "check", "src/app/net.py", "--format", "json")
        self.assertNotIn("DI001", [item["rule"] for item in json.loads(after.stdout)])

    def test_check_missing_path_exits_2_with_message(self) -> None:
        result = run(self.project, "check", "no/such/dir")
        self.assertEqual(result.returncode, 2)
        self.assertIn("no such file or directory: no/such/dir", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_baseline_fast_keeps_problems_of_the_rules_that_need_types(self) -> None:
        shell = self.project / "src" / "app" / "adapters.py"
        shell.write_text("def count() -> int:\n    return 'x'\n", encoding="utf-8")
        self.assertEqual(run(self.project, "baseline").returncode, 0)
        baseline = self.project / ".purist-baseline.json"
        before = json.loads(baseline.read_text(encoding="utf-8"))["problems"]
        self.assertIn("MYPY", [p["rule"] for p in before])
        fast = run(self.project, "baseline", "--fast")
        self.assertEqual(fast.returncode, 0, fast.stderr)
        self.assertIn("this run didn't check (--fast skips", fast.stdout)
        self.assertNotIn("Removed", fast.stdout)
        self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["problems"], before)
        self.assertEqual(run(self.project, "check").returncode, 0)

    def test_baseline_on_some_paths_keeps_the_other_files_problems(self) -> None:
        self.assertEqual(run(self.project, "baseline", "--fast").returncode, 0)
        baseline = self.project / ".purist-baseline.json"
        before = baseline.read_text(encoding="utf-8")
        (self.project / "src" / "app" / "other.py").write_text(
            "def one() -> int:\n    return 1\n", encoding="utf-8"
        )
        result = run(self.project, "baseline", "--fast", "src/app/other.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(baseline.read_text(encoding="utf-8"), before)

    def test_baseline_fast_refuses_to_update_a_version_1_file(self) -> None:
        baseline = self.project / ".purist-baseline.json"
        baseline.write_text('{"version": 1, "fingerprints": []}', encoding="utf-8")
        result = run(self.project, "baseline", "--fast")
        self.assertEqual(result.returncode, 2)
        self.assertIn("version 1 baseline", result.stderr)
        whole = run(self.project, "baseline", "--add")  # a whole run rewrites it
        self.assertEqual(whole.returncode, 0, whole.stderr)
        self.assertEqual(json.loads(baseline.read_text(encoding="utf-8"))["version"], 2)

    def test_baseline_dry_run_writes_nothing(self) -> None:
        result = run(self.project, "baseline", "--fast", "--dry-run")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Would write 1 problem to .purist-baseline.json.", result.stdout)
        self.assertFalse((self.project / ".purist-baseline.json").exists())

    def test_fix_writes_fixes_and_reports_what_is_left(self) -> None:
        shell = self.project / "src" / "app" / "settings.py"
        shell.write_text("RETRIES = 3\nNAMES = ['a']\n", encoding="utf-8")
        before = run(self.project, "check", "--fast")
        self.assertIn("2 fixable with `purist check --fix`.", before.stdout)
        result = run(self.project, "check", "--fast", "--fix")
        self.assertIn("Fixed 2 problems in 1 file: MOD002 (2).", result.stdout)
        self.assertIn("remain", result.stdout.splitlines()[-1])
        self.assertEqual(
            shell.read_text(encoding="utf-8"),
            "from typing import Final\nRETRIES: Final = 3\nNAMES: Final = ['a']\n",
        )
        self.assertIn("MOD001", result.stdout)  # the list is still mutable; not auto-fixable
        self.assertNotRegex(result.stdout, r":\d+:\d+: MOD002")  # fixed: no longer a finding
        self.assertEqual(result.returncode, 1)

    def test_fix_dry_run_prints_a_diff_and_writes_nothing(self) -> None:
        shell = self.project / "src" / "app" / "settings.py"
        shell.write_text("RETRIES = 3\n", encoding="utf-8")
        result = run(self.project, "check", "--fast", "--fix", "--dry-run")
        self.assertEqual(result.returncode, 1)
        self.assertIn("+RETRIES: Final = 3", result.stdout)
        self.assertIn("Would fix 1 problem in 1 file.", result.stderr)
        self.assertEqual(shell.read_text(encoding="utf-8"), "RETRIES = 3\n")
        shell.write_text("from typing import Final\n\nRETRIES: Final = 3\n", encoding="utf-8")
        clean = run(self.project, "check", "--fast", "--fix", "--dry-run")
        self.assertEqual((clean.returncode, clean.stdout), (0, ""))

    def test_fix_with_nothing_fixable_says_so(self) -> None:
        result = run(self.project, "check", "--fast", "--fix")
        self.assertEqual(result.returncode, 1)
        self.assertIn("EFF001", result.stdout)
        self.assertIn("None can be fixed automatically.", result.stdout)
        self.assertNotIn("Fixed", result.stdout + result.stderr)

    def test_fix_with_json_keeps_stdout_for_findings(self) -> None:
        shell = self.project / "src" / "app" / "settings.py"
        shell.write_text("RETRIES = 3\n", encoding="utf-8")
        result = run(self.project, "check", "--fast", "--fix", "--format", "json")
        self.assertNotIn("MOD002", [item["rule"] for item in json.loads(result.stdout)])
        self.assertIn("Fixed 1 problem in 1 file: MOD002 (1).", result.stderr)

    def test_fix_unwritable_file_exits_2(self) -> None:
        shell = self.project / "src" / "app" / "settings.py"
        shell.write_text("RETRIES = 3\n", encoding="utf-8")
        shell.chmod(0o444)
        result = run(self.project, "check", "--fast", "--fix")
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot write", result.stderr)

    def test_dry_run_without_fix_is_a_usage_error(self) -> None:
        result = run(self.project, "check", "--dry-run")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--dry-run only works with --fix", result.stderr)

    def test_version_flag_prints_version(self) -> None:
        result = run(self.project, "--version")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.startswith("purist "))

    def test_zones_and_explain(self) -> None:
        zones = run(self.project, "zones").stdout
        self.assertIn("core    app.domain.pricing", zones)
        self.assertIn("shell   app", zones)
        self.assertIn("EFF001", run(self.project, "explain", "eff001").stdout)
        self.assertIn("(not in tests)", run(self.project, "explain", "SUM004").stdout)
        self.assertEqual(run(self.project, "explain", "NOPE1").returncode, 2)


if __name__ == "__main__":
    unittest.main()


class WholeProjectTest(unittest.TestCase):
    """Rules that compare values written in one file with a dispatch in another."""

    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.project = Path(self.directory.name)
        (self.project / "pyproject.toml").write_text(
            PYPROJECT + 'enable = ["CAS001", "CAS004"]\n', encoding="utf-8"
        )
        package = self.project / "src" / "app" / "domain"
        package.mkdir(parents=True)
        (self.project / "src" / "app" / "__init__.py").write_text("", encoding="utf-8")
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "orders.py").write_text(
            textwrap.dedent(
                """
                from dataclasses import dataclass

                @dataclass(frozen=True)
                class Order:
                    status: str

                def label(order: Order) -> str:
                    if order.status == "open":
                        return "a"
                    elif order.status == "paid":
                        return "b"
                    return "?"

                def dead(a: bool) -> int:
                    if a:
                        return 1
                    elif a:
                        return 2
                    return 0
                """
            ),
            encoding="utf-8",
        )
        (package / "billing.py").write_text(
            textwrap.dedent(
                """
                from app.domain.orders import Order

                def orders() -> list[Order]:
                    return [Order("open"), Order("paid"), Order("refunded")]
                """
            ),
            encoding="utf-8",
        )

    @override
    def tearDown(self) -> None:
        self.directory.cleanup()

    def test_partial_run_skips_rules_that_need_the_whole_project(self) -> None:
        whole = run(self.project, "check", "--format", "json")
        found = {
            (item["rule"], item["line"])
            for item in json.loads(whole.stdout)
            if item["rule"].startswith("CAS")
        }
        self.assertEqual(found, {("CAS004", 9), ("CAS001", 18)})
        (cas004,) = (i for i in json.loads(whole.stdout) if i["rule"] == "CAS004")
        self.assertEqual(cas004["related"], [{"path": "src/app/domain/billing.py", "line": 5}])
        partial = run(self.project, "check", "--format", "json", "src/app/domain/orders.py")
        rules = {item["rule"] for item in json.loads(partial.stdout)}
        self.assertEqual({r for r in rules if r.startswith("CAS")}, {"CAS001"})

    def test_cas001_gives_way_to_mypys_unreachable_report(self) -> None:
        pyproject = self.project / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")
        pyproject.write_text(
            text.replace("[tool.mypy]\n", "[tool.mypy]\nwarn_unreachable = true\n"),
            encoding="utf-8",
        )
        result = run(self.project, "check", "--format", "json")
        found = {(item["rule"], item["line"]) for item in json.loads(result.stdout)}
        self.assertIn(("MYPY", 19), found)
        self.assertNotIn(("CAS001", 18), found)


class PartialRunSuppressionTest(unittest.TestCase):
    """A run on some paths can't see what code in other files does."""

    @override
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.project = Path(self.directory.name)
        (self.project / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
        package = self.project / "src" / "app"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "loader.py").write_text(
            textwrap.dedent(
                """
                from pathlib import Path

                def load(name: str) -> str:
                    return Path(name).read_text()
                """
            ),
            encoding="utf-8",
        )
        (package / "worker.py").write_text(
            textwrap.dedent(
                """
                from collections.abc import Iterator
                from concurrent.futures import ProcessPoolExecutor

                from app.loader import load

                def read_all(names: tuple[str, ...]) -> Iterator[str]:
                    with ProcessPoolExecutor() as pool:
                        yield from pool.map(load, names)  # purist: allow[PAR001] reason="reads"
                """
            ),
            encoding="utf-8",
        )

    @override
    def tearDown(self) -> None:
        self.directory.cleanup()

    def rules(self, *paths: str) -> set[tuple[str, str, int]]:
        result = run(self.project, "check", "--format", "json", *paths)
        return {(item["rule"], item["path"], item["line"]) for item in json.loads(result.stdout)}

    def test_a_suppression_needed_for_code_in_another_file_is_used(self) -> None:
        self.assertEqual(self.rules(), set())

    def test_a_partial_run_that_cannot_see_that_code_does_not_call_it_unused(self) -> None:
        self.assertEqual(self.rules("src/app/worker.py"), set())

    def test_an_unused_suppression_is_still_reported_by_the_whole_run(self) -> None:
        worker = self.project / "src" / "app" / "worker.py"
        worker.write_text(
            worker.read_text(encoding="utf-8").replace("pool.map(load,", "pool.map(str.upper,"),
            encoding="utf-8",
        )
        self.assertEqual(self.rules(), {("SUP003", "src/app/worker.py", 9)})
