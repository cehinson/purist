"""What purist recommends must pass ruff: the ✅ code of every rule's example, and the code
in every rule's advice. A rule that told people to write `X: TypeAlias = int` had them
trade a purist finding for ruff's UP040."""

import ast
import collections
import collections.abc
import json
import re
import subprocess
import sys
import typing
from collections.abc import Sequence
from typing import Final

import pytest

from purist.catalog import RULES_BY_ID
from purist.model import EXAMPLES

SELECT: Final = ("UP", "RUF", "B", "PGH", "SIM", "PL", "FURB", "C4", "PIE", "PERF", "FA")
"""ruff's rules on modern and idiomatic Python."""
SNIPPET_NOISE: Final = (
    "PLE1142",  # `await` outside a function: examples show the line, not its function
    "PLR2004",  # magic values: examples use made-up numbers
    "PIE794",  # a field given twice: the ❌ and the ✅ version
    "SIM114",  # branches with the same body: examples write `...` for each
    "PIE790",  # `...` standing in for a ❌ statement left out
)
ADVICE_NOISE: Final = ("B018",)
"""Advice names things (`Literal`, `__init__`), which parse as expressions on their own."""
FRAGMENTS: Final = frozenset({"IMM002", "SUM009"})
"""Examples written as fragments (decorators without a class, a `def` without a body),
which aren't Python on their own. Every other example must parse."""
CODE: Final = re.compile(r"`([^`]+)`")


def ruff_findings(code: str, ignore: Sequence[str] = ()) -> list[str]:
    """ruff's findings on `code`, with the imports of the `typing` and `collections.abc`
    names it uses added first: without them ruff can't tell `TypeAlias` from any other name.
    Each finding is the code and the line it is on, an import line when that is the one."""
    header = _imports(code)
    text = "".join(f"{line}\n" for line in header) + code
    result = subprocess.run(
        [
            *(sys.executable, "-m", "ruff", "check", "--isolated", "--target-version", "py312"),
            *("--select", ",".join(SELECT), "--ignore", ",".join((*SNIPPET_NOISE, *ignore))),
            *("--output-format", "json", "--stdin-filename", "example.py", "-"),
        ],
        input=text,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = text.splitlines()
    return [
        f"{finding['code']} {lines[finding['location']['row'] - 1].strip()}"
        for finding in json.loads(result.stdout)
    ]


def _imports(code: str) -> list[str]:
    names = {node.id for node in ast.walk(ast.parse(code)) if isinstance(node, ast.Name)}
    found = []
    for name in sorted(names):
        for module in (collections.abc, collections, typing):
            if name in module.__all__:
                found.append(f"from {module.__name__} import {name}")
                break
    return found


def recommended(example: str) -> str:
    """The example with each ❌ statement, one it marks wrong and nothing in it right, left
    out: `...` holds its place, so a class or function around it stays Python."""
    lines = example.splitlines()
    for first, last in sorted(_wrong(ast.parse(example).body, lines), reverse=True):
        indent = lines[first][: len(lines[first]) - len(lines[first].lstrip())]
        lines[first : last + 1] = [f"{indent}..."]
    return "".join(f"{line}\n" for line in lines)


def _wrong(statements: list[ast.stmt], lines: list[str]) -> list[tuple[int, int]]:
    """The 0-based line ranges of the ❌ statements among `statements`, looking inside a
    class or function that has both kinds."""
    found = []
    for statement in statements:
        decorators = getattr(statement, "decorator_list", ())
        first = min([statement.lineno, *(d.lineno for d in decorators)]) - 1
        assert statement.end_lineno is not None  # parsed statements have one
        part = "\n".join(lines[first : statement.end_lineno])
        if "❌" not in part:
            continue
        if "✅" not in part:
            found.append((first, statement.end_lineno - 1))
        elif isinstance(statement, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            found.extend(_wrong(statement.body, lines))
    return found


def test_the_check_finds_a_recommendation_ruff_rejects() -> None:
    assert ruff_findings(recommended("X: TypeAlias = int  # ✅\n")) == [
        "UP040 X: TypeAlias = int  # ✅"
    ]
    assert ruff_findings("def f(s: AbstractSet[int]) -> None: ...\n") == [
        "UP035 from typing import AbstractSet"
    ]
    assert ruff_findings("Y: TypeAlias = int  # noqa: UP040\n") == []
    assert ruff_findings(recommended("X: TypeAlias = int  # ❌\ntype X = int  # ✅\n")) == []


def test_only_known_fragments_dont_parse() -> None:
    unparsed = set()
    for rule_id, example in EXAMPLES.items():
        try:
            ast.parse(example)
        except SyntaxError:
            unparsed.add(rule_id)
    assert unparsed == FRAGMENTS


@pytest.mark.parametrize("rule_id", sorted(set(EXAMPLES) - FRAGMENTS))
def test_recommended_code_in_examples_passes_ruff(rule_id: str) -> None:
    assert ruff_findings(recommended(EXAMPLES[rule_id])) == []


@pytest.mark.parametrize("rule_id", sorted(RULES_BY_ID))
def test_code_in_advice_passes_ruff(rule_id: str) -> None:
    meta = RULES_BY_ID[rule_id]
    for code in CODE.findall(f"{meta.why} {meta.fix}"):
        try:
            ast.parse(code)
        except SyntaxError:
            continue  # a name or a fragment (`except Exception`), not code to check
        assert ruff_findings(f"{code}\n", ADVICE_NOISE) == [], code
