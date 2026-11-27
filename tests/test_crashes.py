"""Crash tests: strictpy must finish on any valid Python, in every zone and tier.

These tests assert nothing about which rules fire. They exist because the worst failure
for a linter is a traceback on someone's real code.
"""

import shutil
import sysconfig
import tempfile
from pathlib import Path
from typing import Final

import pytest

from strictpy.backends.mypy_backend import MypyBackend
from strictpy.catalog import RULES_BY_ID
from strictpy.check import Source, check_sources
from strictpy.config.model import Config
from strictpy.io.allowlist_file import load_allowlist
from strictpy.model.diagnostics import Diagnostic
from strictpy.output.formats import render_json, render_sarif, render_text

CORPUS: Final = Path(__file__).parent / "corpus"
CORPUS_FILES: Final = tuple(sorted(CORPUS.glob("*.py")))
ZONE_CONFIGS: Final = {
    "core": Config(core=("pkg",), core_tests=("tests",)),
    "kernel": Config(kernel=("pkg",)),
    "shell": Config(),
    "root": Config(composition_root=("pkg",)),
}
ALLOWLIST: Final = load_allowlist(())


def _render_all(found: tuple[Diagnostic, ...]) -> None:
    render_text(found)
    render_json(found)
    render_sarif(found, RULES_BY_ID, "test")


@pytest.mark.parametrize("zone", sorted(ZONE_CONFIGS))
@pytest.mark.parametrize("path", CORPUS_FILES, ids=lambda p: p.name)
def test_corpus_all_tiers_every_zone_no_crash(path: Path, zone: str) -> None:
    config = ZONE_CONFIGS[zone]
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        package = root / "pkg"
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")
        target = package / path.name
        shutil.copy(path, target)
        facts = MypyBackend().analyze((target,), root)
    module_types = facts.modules.get(f"pkg.{path.stem}")
    assert module_types is not None, facts.type_errors  # a blocking mypy error skips the tier
    assert module_types.expressions or not path.read_text(encoding="utf-8").strip()
    source = Source(
        path=f"pkg/{path.name}",
        module=f"pkg.{path.stem}",
        is_package=False,
        is_core_test=zone == "core",
        text=path.read_text(encoding="utf-8"),
    )
    fast = check_sources((source,), config, None, allowlist=ALLOWLIST)
    typed = check_sources((source,), config, facts, allowlist=ALLOWLIST)
    _render_all(fast)
    _render_all(typed)


def _stdlib_sources() -> tuple[Source, ...]:
    root = Path(sysconfig.get_paths()["stdlib"])
    files = sorted(
        p
        for p in root.rglob("*.py")
        if "site-packages" not in p.parts and "test" not in p.parts and "idlelib" not in p.parts
    )
    sources: list[Source] = []
    for file in files:
        try:
            text = file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        relative = file.relative_to(root).with_suffix("")
        module = ".".join(relative.parts[:-1] if relative.name == "__init__" else relative.parts)
        sources.append(
            Source(
                path=str(file.relative_to(root)),
                module=f"pkg.{module}",
                is_package=relative.name == "__init__",
                is_core_test=False,
                text=text,
            )
        )
    return tuple(sources)


@pytest.mark.parametrize("zone", ["core", "shell"])
def test_stdlib_syntax_tier_every_file_no_crash(zone: str) -> None:
    found = check_sources(_stdlib_sources(), ZONE_CONFIGS[zone], None, allowlist=ALLOWLIST)
    assert found  # the stdlib breaks plenty of these rules; an empty result means nothing ran
    _render_all(found)
