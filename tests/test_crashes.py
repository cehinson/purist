"""Crash tests: strictpy must finish on any valid Python, in every zone and tier.

These tests assert nothing about which rules fire. They exist because the worst failure
for a linter is a traceback on someone's real code.
"""

import shutil
import sysconfig
import tempfile
from pathlib import Path
from types import MappingProxyType
from typing import Final

import pytest

from strictpy.backends.mypy_backend import MypyBackend
from strictpy.catalog import RULES_BY_ID
from strictpy.check import Source, check_sources, with_line_text
from strictpy.config.model import Config
from strictpy.model.diagnostics import Diagnostic
from strictpy.output.formats import Style, render_concise, render_json, render_sarif, render_text
from strictpy.semantic.allowlist import Allowlist

CORPUS: Final = Path(__file__).parent / "corpus"
# Listed, not globbed, so collecting the tests reads no files.
# test_corpus_list_matches_the_directory keeps the list complete.
CORPUS_FILES: Final = ("broken_and_odd.py", "empty.py", "kitchen_sink.py")
ZONE_CONFIGS: Final = MappingProxyType(
    {
        "core": Config(core=("pkg",), core_tests=("tests",)),
        "kernel": Config(kernel=("pkg",)),
        "shell": Config(),
        "root": Config(composition_root=("pkg",)),
    }
)


def test_corpus_list_matches_the_directory() -> None:
    assert tuple(sorted(p.name for p in CORPUS.glob("*.py"))) == CORPUS_FILES


def _render_all(found: tuple[Diagnostic, ...], sources: tuple[Source, ...]) -> None:
    render_text(with_line_text(found, sources), Style(color=True))
    render_concise(found)
    render_json(found)
    render_sarif(found, RULES_BY_ID, "test")


@pytest.mark.parametrize("zone", sorted(ZONE_CONFIGS))
@pytest.mark.parametrize("name", CORPUS_FILES)
def test_corpus_all_tiers_every_zone_no_crash(
    name: str, zone: str, stdlib_allowlist: Allowlist
) -> None:
    config = ZONE_CONFIGS[zone]
    path = CORPUS / name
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
    fast = check_sources((source,), config, None, allowlist=stdlib_allowlist)
    typed = check_sources((source,), config, facts, allowlist=stdlib_allowlist)
    _render_all(fast, (source,))
    _render_all(typed, (source,))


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
def test_stdlib_syntax_tier_every_file_no_crash(zone: str, stdlib_allowlist: Allowlist) -> None:
    sources = _stdlib_sources()
    found = check_sources(sources, ZONE_CONFIGS[zone], None, allowlist=stdlib_allowlist)
    assert found  # the stdlib breaks plenty of these rules; an empty result means nothing ran
    _render_all(found, sources)
