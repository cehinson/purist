"""Autofixes: what `strictpy check --fix` writes."""

import ast
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Final

from hypothesis import HealthCheck, assume, given, settings

from strictpy.check import Source, check_sources
from strictpy.config.model import Config
from strictpy.fixes import apply_edits, fix_source, import_edits
from strictpy.io.files import write_source
from strictpy.model.diagnostics import Autofix, Diagnostic, Edit, Span
from tests.strategies import programs

STDLIB: Final = frozenset(sys.stdlib_module_names)


def _found(text: str) -> tuple[Diagnostic, ...]:
    source = Source("app/shell.py", "app.shell", is_package=False, is_core_test=False, text=text)
    return check_sources((source,), Config())


def fixed(text: str) -> str:
    text = textwrap.dedent(text).lstrip("\n")
    return fix_source("app/shell.py", text, _found(text), STDLIB).text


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
