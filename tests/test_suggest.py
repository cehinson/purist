"""`strictpy zones --suggest`: shell modules that are already pure."""

import textwrap
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

import pytest

from strictpy import cli
from strictpy.check import UntypedCalls
from strictpy.suggest import Candidate, Suggestion, render_suggestion

PROJECT: Final = MappingProxyType(
    {
        "pyproject.toml": '[tool.strictpy]\ncore = ["existing"]\n',
        "app/__init__.py": "",
        "app/__main__.py": "def run() -> int:\n    return 1\n",
        "app/pricing.py": "def total(xs: tuple[int, ...]) -> int:\n    return sum(xs)\n",
        "app/models.py": (
            "from dataclasses import dataclass\n\n"
            "@dataclass(frozen=True)\nclass Price:\n    amount: int\n"
        ),
        "app/uses_os.py": "import os\n\ndef cwd() -> int:\n    return 1\n",
        "app/orders.py": (
            "def show(n: int) -> None:\n    print(n)\n\n"
            "def double(n: int) -> int:\n    return n * 2\n"
        ),
        "app/service.py": (
            "def a() -> None:\n    print(1)\n\n"
            "def b() -> None:\n    print(2)\n\n"
            "def c() -> None:\n    print(3)\n"
        ),
        "app/consumer.py": "from app.service import a\n\ndef f() -> int:\n    return 1\n",
        "app/chain.py": "from app.consumer import f\n\ndef g() -> int:\n    return 2\n",
        "app/sub/__init__.py": "def h() -> int:\n    return 3\n",
        "app/sub/inner.py": (
            "def p() -> None:\n    print(1)\n\ndef q() -> None:\n    print(2)\n\n"
            "def r() -> None:\n    print(3)\n"
        ),
        "domain/__init__.py": "def k() -> int:\n    return 4\n",
        "domain/rules.py": "def m(x: int) -> int:\n    return x + 1\n",
        "tests/test_app.py": "def test_x() -> None:\n    assert True\n",
    }
)


def _write(root: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def test_suggest_lists_pure_modules_and_what_keeps_others_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, PROJECT)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["zones", "--suggest"]) == 0
    assert capsys.readouterr().out == textwrap.dedent(
        """\
        Pure already; these could be core:
          app.models  (0 functions)
          app.pricing  (1 function)
          domain  (1 function)
          domain.rules  (1 function)
        Close; what keeps these in the shell:
          app.orders
            show: calls `print()`

        In [tool.strictpy]:
          core = ["app.models", "app.pricing", "domain", "existing"]
        """
    )


def test_suggest_with_nothing_pure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"pyproject.toml": "", "app/service.py": PROJECT["app/service.py"]})
    monkeypatch.chdir(tmp_path)
    assert cli.main(["zones", "--suggest"]) == 0
    assert capsys.readouterr().out == "No shell module is pure yet.\n"


def test_render_suggestion_with_only_ready_or_only_close_modules() -> None:
    ready = Suggestion((Candidate("app.a", 2),), (), ("app.a",))
    assert render_suggestion(ready, ()) == (
        "Pure already; these could be core:\n  app.a  (2 functions)\n\n"
        'In [tool.strictpy]:\n  core = ["app.a"]\n'
    )
    close = Suggestion((), (Candidate("app.b", 1, ("f: calls `print()`",)),), ())
    assert render_suggestion(close, ()) == (
        "Close; what keeps these in the shell:\n  app.b\n    f: calls `print()`\n"
    )


def test_untyped_calls_warning_only_when_many(capsys: pytest.CaptureFixture[str]) -> None:
    cli._warn_untyped(UntypedCalls(100, 4, (("a", 4),)))
    assert capsys.readouterr().err == ""
    cli._warn_untyped(UntypedCalls(100, 10, (("a", 6), ("b", 3), ("c", 1), ("d", 1))))
    err = capsys.readouterr().err
    assert err.startswith("strictpy: no types for 10 of 100 calls (10%), most in a (6), b (3), ")
    assert "c (1). Rules that need types skip them." in err
    assert UntypedCalls(0, 0, ()).share == 0.0


def test_untyped_calls_counted_per_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        {
            "pyproject.toml": "",
            "app/__init__.py": "",
            "app/uses.py": (
                "import not_installed_q  # type: ignore[import-not-found]\n\n"
                "def f() -> None:\n    not_installed_q.go()\n    not_installed_q.stop()\n\n"
                "def g() -> int:\n    return len('x')\n"
            ),
        },
    )
    monkeypatch.chdir(tmp_path)
    cli.main(["check", "app"])
    assert "no types for 2 of 3 calls (67%), most in app.uses (2)" in capsys.readouterr().err


def test_suggest_needs_the_type_tier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, {"pyproject.toml": "", "app/pricing.py": PROJECT["app/pricing.py"]})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_type_facts", lambda *_args, **_kwargs: None)
    assert cli.main(["zones", "--suggest"]) == 2
    assert "--suggest needs mypy" in capsys.readouterr().err
