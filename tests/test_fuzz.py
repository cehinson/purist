"""Fuzzing: random programs through every rule, in every zone."""

import tempfile
from pathlib import Path
from typing import Final

from hypothesis import HealthCheck, given, settings

from purist.backends.mypy_backend import MypyBackend
from purist.check import Source, check_sources, with_line_text
from purist.config.model import Config
from purist.output.formats import render_json, render_text
from purist.semantic.allowlist import Allowlist
from purist.semantic.backend import TypesStopped
from purist.semantic.facts import TypeFacts
from tests.strategies import programs

CONFIGS: Final = (
    Config(core=("app.domain",), composition_root=("app.main",), core_tests=("app",)),
    Config(kernel=("app.domain",)),
    Config(),
    Config(composition_root=("app.domain",)),
)


def _source(text: str) -> Source:
    return Source(
        path="app/domain/mod.py",
        module="app.domain.mod",
        is_package=False,
        is_core_test=True,
        text=text,
    )


@settings(max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(programs())
def test_fuzz_syntax_tier_any_program_any_zone_no_crash(
    stdlib_allowlist: Allowlist, text: str
) -> None:
    for config in CONFIGS:
        found = check_sources((_source(text),), config, None, allowlist=stdlib_allowlist)
        render_text(with_line_text(found, (_source(text),)))
        render_json(found)


@settings(max_examples=8, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(programs())
def test_fuzz_type_tier_random_programs_no_crash(stdlib_allowlist: Allowlist, text: str) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        package = root / "app" / "domain"
        package.mkdir(parents=True)
        (root / "app" / "__init__.py").write_text("", encoding="utf-8")
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "mod.py").write_text(text, encoding="utf-8")
        try:
            facts: TypeFacts | None = MypyBackend().analyze((package / "mod.py",), root)
        except TypesStopped:
            facts = None  # mypy rejects the program outright: the syntax tier still runs
    for config in CONFIGS:
        found = check_sources((_source(text),), config, facts, allowlist=stdlib_allowlist)
        render_text(with_line_text(found, (_source(text),)))
