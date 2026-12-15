"""`--fix` must not add type errors: mypy finds none after it that it didn't find before.

The packages are real code nobody wrote for these tests, so they hold cases nobody thought
of. Each kind of bug they found is also a small example here.
"""

import importlib.util
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import MappingProxyType
from typing import Final

import pytest

PACKAGES: Final = ("_pytest", "attr", "cattrs", "coverage", "execnet", "packaging")
"""Installed with the development tools, at the versions in uv.lock."""
ERROR_LINE: Final = re.compile(r"^(?P<path>.+?):\d+:(?:\d+:)? error: (?P<message>.*)$")
FIXED: Final = re.compile(r"^Fixed \d+ problems?", re.MULTILINE)
PYPROJECT: Final = """
[tool.purist]

[tool.mypy]
check_untyped_defs = true
follow_imports = "silent"
ignore_missing_imports = true
"""

EXAMPLES: Final = MappingProxyType(
    {
        "type alias": {
            "m.py": "class A: ...\nclass B: ...\n\nShape = A | B\nLIMIT = 3\n\n"
            "def f(x: Shape) -> None: ...\n",
        },
        "constant another file sets": {
            "settings.py": "DEBUG = False\nLIMIT = 3\n",
            "m.py": "import settings\n\ndef f() -> None:\n    settings.DEBUG = True\n",
        },
        "attribute another file sets": {
            "spec.py": "class Spec:\n    name = 'a'\n    limit = 3\n",
            "m.py": "from spec import Spec\n\ndef f(s: Spec) -> None:\n    s.name = 'b'\n",
        },
        "attribute a protocol declares": {
            "reports.py": "class Xml:\n    kind = 'xml'\n    limit = 3\n",
            "m.py": "from typing import Protocol\nfrom reports import Xml\n\n"
            "class Report(Protocol):\n    kind: str\n\n"
            "def show(r: Report) -> None: ...\n\ndef f() -> None:\n    show(Xml())\n",
        },
        "attribute a library base declares": {
            "m.py": "import email.policy\n\nLIMIT = 3\n\n"
            "class P(email.policy.EmailPolicy):\n    utf8 = True\n",
        },
        "attribute a subclass in another file overrides": {
            "base.py": "class Base:\n    kind = 'base'\n    limit = 3\n",
            "m.py": "from base import Base\n\nclass Child(Base):\n    kind = 'child'\n",
        },
        "typing imported in a function": {
            "m.py": "LIMIT = 3\n\ndef f() -> object:\n    import typing\n\n    return typing.Any\n",
        },
    }
)
"""Each has `= 3` on something `--fix` should still make `Final`."""


def _run(root: Path, module: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", module, *args], cwd=root, capture_output=True, text=True, check=False
    )


def _type_errors(root: Path) -> Counter[tuple[str, str]]:
    """mypy's errors by file and message. Not by line: an added import moves them."""
    result = _run(root, "mypy", "--no-incremental", "--show-column-numbers", ".")
    assert result.returncode in {0, 1}, result.stdout + result.stderr
    matches = (ERROR_LINE.match(line) for line in result.stdout.splitlines())
    return Counter((match["path"], match["message"]) for match in matches if match is not None)


def _assert_fix_keeps_types(root: Path, *paths: str) -> None:
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    before = _type_errors(root)
    result = _run(root, "purist", "check", "--fix", *paths)
    assert result.returncode in {0, 1}, result.stderr
    assert FIXED.search(result.stdout), result.stdout  # else there was nothing to test
    assert _type_errors(root) - before == Counter()


def _write_example(root: Path, name: str) -> None:
    for path, text in EXAMPLES[name].items():
        (root / path).write_text(text, encoding="utf-8")


@pytest.mark.parametrize("name", EXAMPLES)
def test_fix_adds_no_type_errors_to_examples(tmp_path: Path, name: str) -> None:
    _write_example(tmp_path, name)
    _assert_fix_keeps_types(tmp_path)


@pytest.mark.parametrize("name", [name for name, files in EXAMPLES.items() if len(files) > 1])
def test_fix_on_one_file_adds_no_type_errors_to_the_others(tmp_path: Path, name: str) -> None:
    _write_example(tmp_path, name)
    fixable = next(path for path, text in EXAMPLES[name].items() if "= 3" in text)
    _assert_fix_keeps_types(tmp_path, fixable)


@pytest.mark.parametrize("package", PACKAGES)
def test_fix_adds_no_type_errors_to_real_packages(tmp_path: Path, package: str) -> None:
    spec = importlib.util.find_spec(package)
    if spec is None or spec.origin is None:
        pytest.skip(f"{package} is not installed")
    skip = shutil.ignore_patterns("__pycache__")
    shutil.copytree(Path(spec.origin).parent, tmp_path / package, ignore=skip)
    _assert_fix_keeps_types(tmp_path)
