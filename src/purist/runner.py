"""Running a check: the steps the command line and the language server share. Composition
root, with them.

Finding the project, running the type tier, and checking a set of sources. What goes
wrong comes back as values for the caller to show: the command line writes to stderr,
the language server sends a message to the editor.
"""

import dataclasses
import importlib.metadata
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import final

from purist.backends.support import is_supported, mypy_requirement
from purist.catalog import KNOWN_IDS
from purist.check import (
    Analysis,
    Source,
    analyze_sources,
    check_analysis,
    imported_tops,
    with_line_text,
)
from purist.config.load import find_pyproject, load_config
from purist.config.model import Config, ConfigError, unknown_rules
from purist.io.allowlist_file import allowlist_patterns, load_allowlist, with_library_defaults
from purist.io.baseline_file import BaselineError, read_baseline
from purist.io.files import source_root_dirs
from purist.io.packages import read_library_imports
from purist.model.diagnostics import Diagnostic
from purist.model.rules import MYPY_RULE_ID
from purist.semantic.allowlist import Allowlist
from purist.semantic.backend import TypeBackend, TypesStopped
from purist.semantic.facts import TypeFacts
from purist.semantic.io_inference import infer_io_modules
from purist.suppress.baseline import new_violations


@final
@dataclass(frozen=True, slots=True)
class Project:
    """A project's root (where its `pyproject.toml` is) and its config, with the defaults
    for its kind applied."""

    root: Path
    config: Config


@final
@dataclass(frozen=True, slots=True)
class Types:
    """The type tier's facts, None when it didn't run, and what to tell the user about it:
    mypy missing, untested, or failed."""

    facts: TypeFacts | None
    notes: tuple[str, ...] = ()


@final
@dataclass(frozen=True, slots=True)
class Checked:
    """The analysis of a set of sources and what the rules report on them."""

    analysis: Analysis
    diagnostics: tuple[Diagnostic, ...]


def load_project(start: Path) -> Project | ConfigError:
    """The project around `start`: the nearest `pyproject.toml` above it, or `start` with
    the default config."""
    pyproject = find_pyproject(start)
    if pyproject is None:
        return Project(start, with_library_defaults(Config()))
    match load_config(pyproject):
        case ConfigError() as error:
            return error
        case Config() as config:
            unknown = unknown_rules(config, KNOWN_IDS | {MYPY_RULE_ID})
            if unknown is not None:
                return unknown
            return Project(pyproject.parent, with_library_defaults(config))


def type_facts(files: tuple[Path, ...], project: Project, *, fast: bool) -> Types:
    """Run the type backend, unless asked not to or mypy is not installed."""
    if fast or not files:
        return Types(None)
    if importlib.util.find_spec("mypy") is None:
        return Types(None, ("mypy is not installed; running syntax rules only",))
    version = importlib.metadata.version("mypy")
    if is_supported(version):
        return _checked(files, project)
    untested = (
        f"mypy {version} is untested; purist supports mypy{mypy_requirement()}. Trying it anyway."
    )
    try:
        checked = _checked(files, project)
        return Types(checked.facts, (untested, *checked.notes))
    # A crash handler for the callers' entry points: a mypy whose internals changed must
    # not stop the syntax tier.
    except Exception as error:  # noqa: BLE001
        failed = (
            f"the type tier failed with mypy {version} "
            f"({type(error).__name__}: {error}); running syntax rules only"
        )
        return Types(None, (untested, failed))


def with_inferred_io(project: Project, sources: tuple[Source, ...], *, fast: bool) -> Project:
    """Add the library modules found to do I/O by their imports to `io_modules`. Reading
    the libraries takes a moment, so only the full (typed) check does it, and what it read
    is cached in the project."""
    if fast:
        return project
    config = project.config
    names = config.first_party | frozenset(s.module.split(".", maxsplit=1)[0] for s in sources)
    graph = read_library_imports(imported_tops(sources), names, cache=project.root)
    inferred = config.io_modules | infer_io_modules(graph).keys()
    return Project(project.root, dataclasses.replace(config, io_modules=inferred))


def allowlist(config: Config, facts: TypeFacts | None) -> Allowlist:
    """The pure functions, also under the names the type backend resolved them to."""
    canonical = MappingProxyType({}) if facts is None else facts.canonical_names
    return load_allowlist(config.pure_functions, canonical)


def check_project(
    project: Project,
    sources: tuple[Source, ...],
    facts: TypeFacts | None,
    *,
    whole_project: bool = True,
) -> Checked:
    """Analyze `sources` and run every rule on them, after suppressions. `whole_project`
    False when only some paths are checked."""
    config = project.config
    analysis = analyze_sources(
        sources, config, facts, allowlist(config, facts), whole_project=whole_project
    )
    return Checked(analysis, check_analysis(analysis, config, facts))


type Baseline = frozenset[str] | None
"""The fingerprints of the problems a project's baseline records; None without one."""


def read_project_baseline(project: Project) -> Baseline | BaselineError:
    """The project's baseline, if it has one and it exists."""
    if project.config.baseline is None:
        return None
    return read_baseline(project.root / project.config.baseline)


def without_baseline(
    diagnostics: tuple[Diagnostic, ...], sources: tuple[Source, ...], baseline: Baseline
) -> tuple[Diagnostic, ...]:
    """The diagnostics `baseline` doesn't record."""
    if baseline is None:
        return diagnostics
    return new_violations(with_line_text(diagnostics, sources), baseline)


def version() -> str:
    """purist's version, as installed."""
    try:
        return importlib.metadata.version("purist")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _checked(files: tuple[Path, ...], project: Project) -> Types:
    """The type tier's facts, or why it stopped. A stop is the project's to fix (two files
    with one module name, a syntax error), so it is said, not hidden."""
    try:
        facts = _analyze(files, project)
    except TypesStopped as stopped:
        return Types(None, (f"the type tier stopped: {stopped}; running syntax rules only",))
    return Types(facts, facts.notes)


def _analyze(files: tuple[Path, ...], project: Project) -> TypeFacts:
    from purist.backends.mypy_backend import MypyBackend  # noqa: PLC0415 (mypy is optional)

    backend: TypeBackend = MypyBackend()
    config, root = project.config, project.root
    roots = source_root_dirs(root, config)
    names = allowlist_patterns(config.pure_functions)
    return backend.analyze(files, root, search_paths=roots, names=names)
