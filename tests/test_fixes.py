"""Autofixes: what `strictpy check --fix` writes."""

import ast
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Final

from hypothesis import HealthCheck, assume, given, settings

from strictpy.check import Source, check_sources
from strictpy.config.model import Config, Zone
from strictpy.fixes import apply_edits, fix_source, import_edits
from strictpy.io.files import write_source
from strictpy.model.diagnostics import Autofix, Diagnostic, Edit, Span
from strictpy.syntax.rules import imm, res
from tests.strategies import programs
from tests.support import run_typed

STDLIB: Final = frozenset(sys.stdlib_module_names)


def _found(text: str) -> tuple[Diagnostic, ...]:
    source = Source("app/shell.py", "app.shell", is_package=False, is_core_test=False, text=text)
    return check_sources((source,), Config())


def fixed(text: str) -> str:
    text = textwrap.dedent(text).lstrip("\n")
    return fix_source("app/shell.py", text, _found(text), STDLIB).text


def typed_fixed(text: str) -> str:
    """`text` fixed with mypy's types, by the rules whose fixes need them."""
    text = textwrap.dedent(text).lstrip("\n")
    found = run_typed(text, (*imm.RULES, *res.RULES), zone=Zone.SHELL)
    return fix_source("test.py", text, found, STDLIB).text


def test_fix_adds_final_and_imports_it() -> None:
    assert fixed("LIMIT = 3\n") == "from typing import Final\nLIMIT: Final = 3\n"


def test_fix_import_goes_after_docstring_and_leading_imports() -> None:
    source = '"""Doc."""\n\nimport os\n\nSEP = os.sep\n'
    expected = '"""Doc."""\n\nimport os\nfrom typing import Final\n\nSEP: Final = os.sep\n'
    assert fixed(source) == expected


def test_fix_import_joins_the_stdlib_block_in_sorted_position() -> None:
    source = (
        '"""Doc."""\n\nimport sys\nfrom dataclasses import dataclass\n'
        "from zoneinfo import ZoneInfo\n\nfrom app.core import thing\n\nX = 1\n"
    )
    assert fixed(source) == (
        '"""Doc."""\n\nimport sys\nfrom dataclasses import dataclass\nfrom typing import Final\n'
        "from zoneinfo import ZoneInfo\n\nfrom app.core import thing\n\nX: Final = 1\n"
    )
    last = "import os\nfrom collections import deque\n\nfrom . import sibling\n\nX = 1\n"
    assert fixed(last) == (
        "import os\nfrom collections import deque\nfrom typing import Final\n\n"
        "from . import sibling\n\nX: Final = 1\n"
    )


def test_fix_import_without_other_imports_goes_after_docstring_and_future() -> None:
    assert fixed('"""Doc."""\n\nX = 1\n') == (
        '"""Doc."""\nfrom typing import Final\n\nX: Final = 1\n'
    )
    assert fixed("from __future__ import annotations\n\nX = 1\n") == (
        "from __future__ import annotations\nfrom typing import Final\n\nX: Final = 1\n"
    )


def test_fix_import_without_a_stdlib_block_gets_its_own() -> None:
    source = "from __future__ import annotations\n\nimport requests\n\nX = 1\n"
    assert fixed(source) == (
        "from __future__ import annotations\n\nfrom typing import Final\n\n"
        "import requests\n\nX: Final = 1\n"
    )


def test_fix_import_keeps_shebang_and_decorators_below_it_in_place() -> None:
    source = "#!/usr/bin/env python\n@decorate\ndef f():\n    pass\n\nX = 1\n"
    assert fixed(source) == (
        "#!/usr/bin/env python\nfrom typing import Final\n@decorate\ndef f():\n    pass\n\n"
        "X: Final = 1\n"
    )


def test_fix_extends_a_one_line_typing_import() -> None:
    source = "from typing import cast as c, Protocol, TYPE_CHECKING  # keep\n\nX = 1\n"
    assert fixed(source) == (
        "from typing import TYPE_CHECKING, Final, Protocol, cast as c  # keep\n\nX: Final = 1\n"
    )


def test_fix_adds_a_line_next_to_a_multi_line_or_star_import() -> None:
    multi = "from typing import (\n    Protocol,\n)\n\nX = 1\n"
    assert fixed(multi) == (
        "from typing import (\n    Protocol,\n)\nfrom typing import Final\n\nX: Final = 1\n"
    )
    star = "from typing import *\n\nX = 1\n"
    assert fixed(star) == "from typing import *\nfrom typing import Final\n\nX: Final = 1\n"


def test_fix_uses_the_name_already_imported() -> None:
    assert fixed("from typing import Final as F\nX = 1\n") == (
        "from typing import Final as F\nX: F = 1\n"
    )
    assert fixed("import typing as t\nX = 1\n") == "import typing as t\nX: t.Final = 1\n"


def test_fix_wraps_an_existing_annotation() -> None:
    assert fixed("from typing import Final\nX: int = 1\n") == (
        "from typing import Final\nX: Final[int] = 1\n"
    )


def test_fix_leaves_implicit_aliases_to_the_author() -> None:
    # `type X = ...` can change runtime behavior; `X: TypeAlias` trips ruff's UP040.
    source = 'from typing import Annotated\n\nUserId = Annotated[int, "user"]\nLIMIT = 3\n'
    assert fixed(source) == (
        'from typing import Annotated, Final\n\nUserId = Annotated[int, "user"]\nLIMIT: Final = 3\n'
    )
    assert fixed('from typing import Annotated\n\nUserId = Annotated[int, "user"]\n') == (
        'from typing import Annotated\n\nUserId = Annotated[int, "user"]\n'
    )


def test_fix_skips_names_that_final_would_break() -> None:
    rebound = "X = 1\nX = 2\n"
    declared = "COUNT = 0\n\ndef bump():\n    global COUNT\n    COUNT += 1\n"
    shadowed = "class Final:\n    pass\n\nX = 1\n"
    loop = "for I in range(3):\n    pass\nI = 4\n"
    for source in (rebound, declared, shadowed, loop):
        assert fixed(source) == source


# --- SUP003: unused suppressions -------------------------------------------------------

UNUSED: Final = '# strictpy: allow[EFF001] reason="r"'
"""EFF001 is a core rule, so in the shell this suppression is never used."""


def test_fix_removes_an_unused_suppression_and_the_space_before_it() -> None:
    assert fixed(f"def f() -> int:\n    return 1  {UNUSED}\n") == (
        "def f() -> int:\n    return 1\n"
    )


def test_fix_keeps_the_rest_of_a_comment_around_an_unused_suppression() -> None:
    source = f"def f() -> int:\n    return 1  # noqa: E501  {UNUSED}\n"
    assert fixed(source) == "def f() -> int:\n    return 1  # noqa: E501\n"


def test_fix_removes_the_line_of_an_unused_suppression_on_its_own() -> None:
    source = f"def f() -> int:\n    {UNUSED}\n    return 1\n"
    assert fixed(source) == "def f() -> int:\n    return 1\n"


def test_fix_removal_counts_bytes_after_non_ascii_code() -> None:
    assert fixed(f'def f() -> str:\n    return "äö"  {UNUSED}\n') == (
        'def f() -> str:\n    return "äö"\n'
    )


def test_fix_leaves_suppressions_inside_other_text_alone() -> None:
    after = f"def f() -> int:\n    return 1  {UNUSED} because\n"
    within = f"def f() -> int:\n    return 1  # see{UNUSED[1:]}\n"
    for source in (after, within):
        assert [d.rule_id for d in _found(source)] == ["SUP003"]
        assert fixed(source) == source


def test_suppressions_of_rules_that_did_not_run_are_not_unused() -> None:
    # RES001 needs types: without them (`--fast`) its suppression can't be judged.
    typed = 'def f() -> None:\n    open("x")  # strictpy: allow[RES001] reason="r"\n'
    # SUM004 is turned off here.
    off = 'class A:  # strictpy: allow[SUM004] reason="r"\n    pass\n'
    disabled = Config(disable=frozenset({"SUM004"}))
    for source, config in ((typed, Config()), (off, disabled)):
        file = Source(
            "app/shell.py", "app.shell", is_package=False, is_core_test=False, text=source
        )
        assert "SUP003" not in {d.rule_id for d in check_sources((file,), config)}, source


# --- IMM006: class attributes -----------------------------------------------------------


def test_fix_makes_a_class_constant_final() -> None:
    source = """
        class Retry:
            limit = 3
            delay: float = 0.5
        """
    assert typed_fixed(source) == (
        "from typing import Final\nclass Retry:\n"
        "    limit: Final = 3\n    delay: Final[float] = 0.5\n"
    )


def test_fix_skips_class_attributes_final_would_break() -> None:
    sources = (
        # assigned through the class, or with setattr
        "class A:\n    limit = 3\n\n\nA.limit = 4\n",
        'class A:\n    limit = 3\n\n\nsetattr(A, "limit", 4)\n',
        # bound twice in the class body, or with another name
        "class A:\n    low = high = 3\n",
        "class A:\n    limit = 3\n    if limit:\n        limit = 4\n",
        # `Final[ClassVar[int]]` is not a type; a string may hide a ClassVar
        "from typing import ClassVar\n\n\nclass A:\n    limit: ClassVar[int] = 3\n",
        'class A:\n    limit: "int" = 3\n',
    )
    for source in sources:
        assert any(d.rule_id == "IMM006" for d in run_typed(source, imm.RULES, zone=Zone.SHELL))
        assert typed_fixed(source) == source, source


# --- RES001: open(...).read() -----------------------------------------------------------


def test_fix_reads_a_literal_path_with_path_read_text() -> None:
    source = """
        def load() -> str:
            return open("config.toml", encoding="utf-8").read()
        """
    assert typed_fixed(source) == (
        "from pathlib import Path\ndef load() -> str:\n"
        '    return Path("config.toml").read_text(encoding="utf-8")\n'
    )


def test_fix_reads_modes_and_path_objects() -> None:
    source = """
        from pathlib import Path


        def load(path: Path) -> tuple[str, bytes, str]:
            text = open(path, "rt", errors="replace").read()
            data = open(path / "x", mode="rb").read()
            last = open(path, encoding="utf-8", mode="r").read()
            return text, data, last
        """
    assert typed_fixed(source) == textwrap.dedent("""\
        from pathlib import Path


        def load(path: Path) -> tuple[str, bytes, str]:
            text = Path(path).read_text(errors="replace")
            data = Path(path / "x").read_bytes()
            last = Path(path).read_text(encoding="utf-8")
            return text, data, last
        """)


def test_fix_leaves_reads_that_path_would_change() -> None:
    sources = (
        # a string Path would read differently, or one that could be anything
        'def f() -> str:\n    return open("logs/").read()\n',
        'def f() -> str:\n    return open("").read()\n',
        "def f(name: str) -> str:\n    return open(name).read()\n",
        "def f(fd: int) -> str:\n    return open(fd).read()\n",
        # arguments read_text doesn't take, or not a plain reading mode
        'def f() -> str:\n    return open("a", newline="").read()\n',
        'def f() -> str:\n    return open("a", "r+").read()\n',
        'def f() -> bytes:\n    return open("a", "rb", encoding="utf-8").read()\n',
        'def f(mode: str) -> str:\n    return open("a", mode).read()\n',
        'def f() -> str:\n    return open("a", encoding="utf-8", mode="r", errors="x").read()\n',
        # not the builtin `open`
        'import gzip\n\n\ndef f() -> bytes:\n    return gzip.open("a").read()\n',
        # a partial read, and a comment the fix would delete
        'def f() -> str:\n    return open("a").read(10)\n',
        'def f() -> str:\n    return open(\n        "a",  # the file\n    ).read()\n',
        # `Path` means something else here
        'def f(Path: int) -> str:\n    return open("a").read()\n',
    )
    for source in sources:
        assert any(d.rule_id == "RES001" for d in run_typed(source, res.RULES, zone=Zone.SHELL))
        assert typed_fixed(source) == source, source


def test_fix_columns_are_utf8_bytes() -> None:
    assert fixed("ÄRGER = 'ö'\n") == "from typing import Final\nÄRGER: Final = 'ö'\n"


def test_fix_source_without_fixes_is_unchanged() -> None:
    result = fix_source("app/shell.py", "x = [1]\n", (), STDLIB)
    assert (result.text, result.count) == ("x = [1]\n", 0)


def _diagnostic(line: int, col: int, end: int, text: str) -> Diagnostic:
    span = Span("f.py", line, col, line, end)
    return Diagnostic("MOD002", span, "w", "w", "f", Autofix((Edit(span, text),)))


def test_fix_source_overlapping_fixes_first_wins() -> None:
    first, second = _diagnostic(1, 4, 7, "abc"), _diagnostic(1, 6, 9, "xyz")
    result = fix_source("f.py", "x = 1234567\n", (second, first), STDLIB)
    assert (result.text, result.count) == ("x = abc4567\n", 1)


def test_apply_edits_appends_past_the_end_and_keeps_insertion_order() -> None:
    end = Span("f.py", 2, 0, 2, 0)
    assert apply_edits("a", (Edit(end, "b"),)) == "a\nb"
    here = Span("f.py", 1, 1, 1, 1)
    assert apply_edits("ac\n", (Edit(here, "1"), Edit(here, "2"))) == "a12c\n"


def test_import_edits_on_an_empty_module_go_first() -> None:
    (edit,) = import_edits("f.py", ast.parse(""), frozenset({"typing.Final"}), STDLIB)
    assert edit == Edit(Span("f.py", 1, 0, 1, 0), "from typing import Final\n")


def test_write_source_keeps_crlf_and_reports_errors() -> None:
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory) / "m.py"
        file.write_bytes(b"X = 1\r\n")
        assert write_source(file, "X: Final = 1\n") is None
        assert file.read_bytes() == b"X: Final = 1\r\n"
        assert write_source(Path(directory) / "missing" / "m.py", "") is not None


def _parses(text: str) -> bool:
    try:
        ast.parse(text)
    except SyntaxError:
        return False
    return True


@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(programs())
def test_fix_any_program_still_parses_and_leaves_nothing_fixable(text: str) -> None:
    assume(_parses(text))  # the generator also makes broken files; those are never fixed
    result = fix_source("app/shell.py", text, _found(text), STDLIB)
    ast.parse(result.text)
    left = [d for d in _found(result.text) if d.autofix is not None]
    assert left == [], result.text
