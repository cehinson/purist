"""The supported mypy range, and what the CLI does with a mypy outside it."""

import contextlib
import io
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from purist import cli
from purist.backends import is_supported, mypy_requirement
from purist.backends.support import mypy_minimum


class SupportedRangeTest(unittest.TestCase):
    def test_is_supported_inside_the_range_only(self) -> None:
        for version in ("2.4.1", "2.4.9", "2.4.1rc1", "2.4.3+dev.ab12"):
            self.assertTrue(is_supported(version), version)
        for version in ("2.4", "2.4.0", "2.5", "2.5.0", "2.5.0rc1", "3.0.0", "", "dev"):
            self.assertFalse(is_supported(version), version)

    def test_mypy_requirement_matches_pyproject(self) -> None:
        pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
        project = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        pinned = f"mypy{mypy_requirement()}"
        self.assertEqual(mypy_requirement(), ">=2.4.1,<2.5")
        self.assertEqual(mypy_minimum(), ">=2.4.1")
        extra = project["project"]["optional-dependencies"]["types"]
        self.assertEqual(extra, [f"mypy{mypy_minimum()}"])
        self.assertIn(pinned, project["dependency-groups"]["dev"])


def _check(version: str, *, breaks: bool) -> tuple[list[str], str]:
    """Run `purist check` in a small project as if `version` of mypy were installed."""
    with tempfile.TemporaryDirectory() as directory:
        project = Path(directory)
        (project / "pyproject.toml").write_text('[tool.purist]\ncore = ["app"]\n')
        (project / "app").mkdir()
        (project / "app" / "__init__.py").write_text("")
        (project / "app" / "rates.py").write_text(
            "def rate(x: list[int]) -> int:\n    print(x)\n    return 1\n"
        )
        out, err = io.StringIO(), io.StringIO()
        failure = AttributeError("'MypyFile' object has no attribute 'names'")
        analyze = mock.patch(
            "purist.backends.mypy_backend.MypyBackend.analyze", side_effect=failure
        )
        with (
            contextlib.chdir(project),
            mock.patch("importlib.metadata.version", return_value=version),
            analyze if breaks else contextlib.nullcontext(),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            cli.main(["check", "--format", "json"])
    return sorted(item["rule"] for item in json.loads(out.getvalue())), err.getvalue()


class UntestedMypyTest(unittest.TestCase):
    def test_untested_mypy_is_tried_with_a_warning(self) -> None:
        rules, err = _check("2.9.0", breaks=False)
        self.assertEqual(rules, ["EFF001", "IMM005"])  # IMM005 needs types: the tier ran
        self.assertIn("mypy 2.9.0 is untested; purist supports mypy>=2.4.1,<2.5", err)

    def test_untested_mypy_that_breaks_falls_back_to_syntax_rules(self) -> None:
        rules, err = _check("2.9.0", breaks=True)
        self.assertEqual(rules, ["EFF001"])
        self.assertIn(
            "the type tier failed with mypy 2.9.0 (AttributeError: 'MypyFile' object has no "
            "attribute 'names'); running syntax rules only",
            err,
        )

    def test_supported_mypy_that_breaks_is_a_bug_and_raises(self) -> None:
        with self.assertRaises(AttributeError):
            _check("2.4.1", breaks=True)


if __name__ == "__main__":
    unittest.main()
