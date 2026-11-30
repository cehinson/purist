"""Command line interface. Composition root: reads config and files, wires, prints."""

import argparse
import dataclasses
import difflib
import importlib.metadata
import importlib.util
import sys
from collections.abc import Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final

from strictpy.backends.support import is_supported, mypy_requirement
from strictpy.catalog import RULES_BY_ID, rule_meta
from strictpy.check import (
    Source,
    UntypedCalls,
    analyze_sources,
    check_analysis,
    check_sources,
    imported_tops,
    source_zone,
    with_line_text,
)
from strictpy.config.load import find_pyproject, load_config
from strictpy.config.model import Config, ConfigError
from strictpy.fixes import Fixed, fix_source
from strictpy.io.allowlist_file import allowlist_patterns, load_allowlist, with_library_defaults
from strictpy.io.baseline_file import BaselineError, read_baseline, write_baseline
from strictpy.io.files import discover, load_sources, write_source
from strictpy.io.git import GitError, changed_lines
from strictpy.io.packages import read_library_imports
from strictpy.model.diagnostics import Diagnostic, sort_key
from strictpy.output.formats import (
    Format,
    render_json,
    render_rule,
    render_rule_list,
    render_sarif,
    render_text,
    summary,
)
from strictpy.semantic.allowlist import Allowlist
from strictpy.semantic.backend import TypeBackend
from strictpy.semantic.facts import TypeFacts
from strictpy.semantic.io_inference import infer_io_modules
from strictpy.suggest import render_suggestion, suggest_core
from strictpy.suppress.baseline import fingerprints, new_violations, shrink
from strictpy.suppress.comments import parse_suppressions
from strictpy.suppress.diff import new_suppressions, only_changed

EXIT_CLEAN: Final = 0
EXIT_VIOLATIONS: Final = 1
EXIT_ERROR: Final = 2


EXIT_INTERRUPTED: Final = 130


def main(argv: Sequence[str] | None = None) -> int:
    """Run strictpy and return the process exit code."""
    try:
        return _run(_parser().parse_args(argv))
    except KeyboardInterrupt:
        sys.stderr.write("strictpy: interrupted\n")
        return EXIT_INTERRUPTED


def _run(args: argparse.Namespace) -> int:
    match args.command:
        case "rules":
            sys.stdout.write(render_rule_list(tuple(RULES_BY_ID.values())))
            return EXIT_CLEAN
        case "explain":
            return _explain(args.rule)
        case _:
            pass
    if args.command == "check" and args.dry_run and not args.fix:
        sys.stderr.write("strictpy: --dry-run only works with --fix\n")
        return EXIT_ERROR
    project = _load_project()
    if isinstance(project, ConfigError):
        sys.stderr.write(f"strictpy: {project.message}\n")
        return EXIT_ERROR
    root, project_config = project
    config = with_library_defaults(project_config)
    paths = tuple(Path(p) for p in args.paths) or (root,)
    missing = tuple(path for path in paths if not path.exists())
    if missing:
        sys.stderr.write(f"strictpy: no such file or directory: {missing[0]}\n")
        return EXIT_ERROR
    files = discover(paths, root, config)
    if not files:
        sys.stderr.write("strictpy: no Python files found (check the paths and `exclude`)\n")
    sources, read_errors = load_sources(files, root, config)
    match args.command:
        case "zones" if args.suggest:
            return _suggest(root, config, files, sources)
        case "zones":
            sys.stdout.write(
                "".join(f"{source_zone(s, config).value:7} {s.module}\n" for s in sources)
            )
            return EXIT_CLEAN
        case "baseline":
            facts = _type_facts(files, root, config, fast=args.fast)
            _warn_unresolved(facts, sources, config)
            config = _with_inferred_io(root, config, sources, fast=facts is None)
            return _baseline(root, config, sources, facts, dry_run=args.dry_run)
        case _:
            facts = _type_facts(files, root, config, fast=args.fast)
            _warn_unresolved(facts, sources, config)
            config = _with_inferred_io(root, config, sources, fast=facts is None)
            return _check(
                root, config, sources=sources, read_errors=read_errors, facts=facts, args=args
            )


def _suggest(
    root: Path, config: Config, files: tuple[Path, ...], sources: tuple[Source, ...]
) -> int:
    """`strictpy zones --suggest`: the shell modules that could be core. Purity needs the
    call graph, so this needs the type tier."""
    facts = _type_facts(files, root, config, fast=False)
    if facts is None:
        sys.stderr.write("strictpy: --suggest needs mypy, to tell which functions are pure\n")
        return EXIT_ERROR
    _warn_unresolved(facts, sources, config)
    config = _with_inferred_io(root, config, sources, fast=False)
    analysis = analyze_sources(sources, config, facts, _allowlist(config, facts))
    sys.stdout.write(render_suggestion(suggest_core(analysis), config.core))
    return EXIT_CLEAN


def _type_facts(
    files: tuple[Path, ...], root: Path, config: Config, *, fast: bool
) -> TypeFacts | None:
    """Run the type backend, unless asked not to or mypy is not installed."""
    if fast or not files:
        return None
    if importlib.util.find_spec("mypy") is None:
        sys.stderr.write("strictpy: mypy is not installed; running syntax rules only\n")
        return None
    version = importlib.metadata.version("mypy")
    if is_supported(version):
        return _analyze(files, root, config)
    sys.stderr.write(
        f"strictpy: mypy {version} is untested; strictpy supports mypy{mypy_requirement()}. "
        "Trying it anyway.\n"
    )
    try:
        return _analyze(files, root, config)
    # The root's crash handler: a mypy whose internals changed must not stop the syntax tier.
    except Exception as error:  # noqa: BLE001
        sys.stderr.write(
            f"strictpy: the type tier failed with mypy {version} "
            f"({type(error).__name__}: {error}); running syntax rules only\n"
        )
        return None


def _with_inferred_io(
    root: Path, config: Config, sources: tuple[Source, ...], *, fast: bool
) -> Config:
    """Add the library modules found to do I/O by their imports to `io_modules`. Reading
    the libraries takes a moment, so only the full (typed) check does it, and what it read
    is cached in the project."""
    if fast:
        return config
    project = config.first_party | frozenset(s.module.split(".", maxsplit=1)[0] for s in sources)
    graph = read_library_imports(imported_tops(sources), project, cache=root)
    return dataclasses.replace(
        config, io_modules=config.io_modules | infer_io_modules(graph).keys()
    )


def _warn_unresolved(facts: TypeFacts | None, sources: tuple[Source, ...], config: Config) -> None:
    """Say which imported packages mypy could not see: rules that need types are blind to
    them, so their absence must not look like a clean result."""
    if facts is None:
        return
    project = config.first_party | frozenset(s.module.split(".", maxsplit=1)[0] for s in sources)
    unresolved = sorted(facts.unresolved - project)
    if not unresolved:
        return
    installed = tuple(name for name in unresolved if importlib.util.find_spec(name) is not None)
    absent = tuple(name for name in unresolved if name not in installed)
    sys.stderr.write(unresolved_warning(absent, installed))


def unresolved_warning(absent: Sequence[str], untyped: Sequence[str]) -> str:
    """The warning for packages mypy could not see, split by why."""
    parts = (
        *((f"not installed: {', '.join(absent)}",) if absent else ()),
        *((f"installed without type information: {', '.join(untyped)}",) if untyped else ()),
    )
    return (
        f"strictpy: mypy can't see some imported packages ({'; '.join(parts)}). Rules that "
        "need types say nothing about code that uses them. Install them where strictpy "
        "runs, or add their stubs (`types-...`).\n"
    )


UNTYPED_SHOWN: Final = 0.05
"""Below this share of untyped calls, the warning would be noise: a few calls on lines the
backend skips, or values typed `Any` on purpose."""
UNTYPED_MODULES_SHOWN: Final = 3


def _warn_untyped(calls: UntypedCalls) -> None:
    """Say how much of the code the type tier couldn't follow, so a clean result isn't
    mistaken for a checked one."""
    if calls.share < UNTYPED_SHOWN:
        return
    worst = ", ".join(f"{m} ({n})" for m, n in calls.by_module[:UNTYPED_MODULES_SHOWN])
    sys.stderr.write(
        f"strictpy: no types for {calls.untyped} of {calls.total} calls "
        f"({calls.share:.0%}), most in {worst}. Rules that need types skip them. Install the "
        "project's dependencies where strictpy runs, and type-check with `strict = true`.\n"
    )


def _analyze(files: tuple[Path, ...], root: Path, config: Config) -> TypeFacts:
    from strictpy.backends.mypy_backend import MypyBackend  # noqa: PLC0415 (mypy is optional)

    backend: TypeBackend = MypyBackend()
    roots = tuple(root / r for r in config.source_roots if (root / r).is_dir())
    names = allowlist_patterns(config.pure_functions)
    return backend.analyze(files, root, search_paths=roots, names=names)


def _allowlist(config: Config, facts: TypeFacts | None) -> Allowlist:
    """The pure functions, also under the names the type backend resolved them to."""
    canonical = MappingProxyType({}) if facts is None else facts.canonical_names
    return load_allowlist(config.pure_functions, canonical)


def _check(  # noqa: PLR0913
    root: Path,
    config: Config,
    *,
    sources: tuple[Source, ...],
    read_errors: tuple[Diagnostic, ...],
    facts: TypeFacts | None,
    args: argparse.Namespace,
) -> int:
    analysis = analyze_sources(sources, config, facts, _allowlist(config, facts))
    if facts is not None:
        _warn_untyped(analysis.untyped_calls())
    diagnostics = (*read_errors, *check_analysis(analysis, config, facts))
    baseline = (
        None
        if args.no_baseline or config.baseline is None
        else read_baseline(root / config.baseline)
    )
    if isinstance(baseline, BaselineError):
        sys.stderr.write(f"strictpy: {baseline.message}\n")
        return EXIT_ERROR
    shown = (
        diagnostics
        if baseline is None
        else new_violations(with_line_text(diagnostics, sources), baseline)
    )
    hidden = len(diagnostics) - len(shown)
    if args.diff is not None:
        changed = changed_lines(root, args.diff)
        if isinstance(changed, GitError):
            sys.stderr.write(f"strictpy: --diff {args.diff}: {changed.message}\n")
            return EXIT_ERROR
        suppressions = tuple(
            s
            for source in sources
            for s in parse_suppressions(source.text, source.path).suppressions
        )
        added = new_suppressions(suppressions, changed, config.suppression_budget)
        shown = tuple(sorted((*only_changed(shown, changed), *added), key=sort_key))
    if args.fix:
        fixes = _fixes(sources, shown)
        if args.dry_run:
            return _show_fixes(fixes)
        if fixes:
            return _write_fixes(root, fixes, args)
    fixable = sum(d.autofix is not None for d in shown)
    output_format = Format(args.format)
    match output_format:
        case Format.TEXT:
            sys.stdout.write(render_text(shown) + summary(len(shown), hidden, fixable))
        case Format.JSON:
            sys.stdout.write(render_json(shown))
        case Format.SARIF:
            sys.stdout.write(render_sarif(shown, RULES_BY_ID, _version()))
        case Format.HOOK:
            if shown:
                sys.stderr.write(render_text(shown) + summary(len(shown), hidden, fixable))
                return EXIT_ERROR
            return EXIT_CLEAN
    return EXIT_VIOLATIONS if shown else EXIT_CLEAN


def _fixes(
    sources: tuple[Source, ...], shown: tuple[Diagnostic, ...]
) -> tuple[tuple[Source, Fixed], ...]:
    """The files `--fix` changes: only problems `check` would report here are fixed."""
    by_path: dict[str, list[Diagnostic]] = {}
    for diagnostic in shown:
        if diagnostic.autofix is not None:
            by_path.setdefault(diagnostic.span.path, []).append(diagnostic)
    stdlib = frozenset(sys.stdlib_module_names)
    fixed = (
        (source, fix_source(source.path, source.text, by_path[source.path], stdlib))
        for source in sources
        if source.path in by_path
    )
    return tuple((source, result) for source, result in fixed if result.count)


def _show_fixes(fixes: tuple[tuple[Source, Fixed], ...]) -> int:
    """`--fix --dry-run`: a unified diff on stdout; exit 1 if anything would change."""
    for source, fixed in fixes:
        sys.stdout.writelines(
            difflib.unified_diff(
                source.text.splitlines(keepends=True),
                fixed.text.splitlines(keepends=True),
                f"a/{source.path}",
                f"b/{source.path}",
            )
        )
    count = sum(fixed.count for _, fixed in fixes)
    sys.stderr.write(f"Would fix {_plural(count, 'problem')} in {_plural(len(fixes), 'file')}.\n")
    return EXIT_VIOLATIONS if fixes else EXIT_CLEAN


def _write_fixes(
    root: Path, fixes: tuple[tuple[Source, Fixed], ...], args: argparse.Namespace
) -> int:
    """Write the fixed files, then check again and report what is left."""
    for source, fixed in fixes:
        error = write_source(root / source.path, fixed.text)
        if error is not None:
            sys.stderr.write(f"strictpy: {error}\n")
            return EXIT_ERROR
    count = sum(fixed.count for _, fixed in fixes)
    sys.stderr.write(f"Fixed {_plural(count, 'problem')} in {_plural(len(fixes), 'file')}.\n")
    return _run(argparse.Namespace(**{**vars(args), "fix": False}))


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _baseline(
    root: Path,
    config: Config,
    sources: tuple[Source, ...],
    facts: TypeFacts | None,
    *,
    dry_run: bool,
) -> int:
    if config.baseline is None:
        sys.stderr.write('strictpy: set `baseline = "<file>"` in [tool.strictpy] first\n')
        return EXIT_ERROR
    path = root / config.baseline
    existing = read_baseline(path)
    if isinstance(existing, BaselineError):
        sys.stderr.write(f"strictpy: {existing.message}\n")
        return EXIT_ERROR
    found = check_sources(sources, config, facts, allowlist=_allowlist(config, facts))
    current = frozenset(fingerprints(with_line_text(found, sources)))
    updated = shrink(current, existing)
    if not dry_run:
        error = write_baseline(path, updated)
        if error is not None:
            sys.stderr.write(f"strictpy: {error.message}\n")
            return EXIT_ERROR
    verb = "Would write" if dry_run else "Wrote"
    sys.stdout.write(f"{verb} {len(updated)} entries to {config.baseline}.\n")
    removed = 0 if existing is None else len(existing - updated)
    if removed:
        sys.stdout.write(f"{removed} fixed entries {'would be' if dry_run else 'were'} removed.\n")
    not_added = len(current - updated)
    if not_added:
        sys.stdout.write(f"{not_added} new problems were not added; fix them instead.\n")
    return EXIT_CLEAN


def _explain(rule_id: str) -> int:
    meta = rule_meta(rule_id)
    if meta is None:
        sys.stderr.write(f"strictpy: unknown rule `{rule_id}` (see `strictpy rules`)\n")
        return EXIT_ERROR
    sys.stdout.write(render_rule(meta))
    return EXIT_CLEAN


def _load_project() -> tuple[Path, Config] | ConfigError:
    cwd = Path.cwd()
    pyproject = find_pyproject(cwd)
    if pyproject is None:
        return cwd, Config()
    config = load_config(pyproject)
    if isinstance(config, ConfigError):
        return config
    return pyproject.parent, config


EXAMPLES: Final = """\
examples:
  strictpy check                         check the whole project (syntax + type rules)
  strictpy check --fast src/app/core.py  syntax rules only, for quick feedback
  strictpy check --format hook FILE      for agent hooks: problems on stderr, exit 2
  strictpy baseline                      record existing problems so only new ones fail
  strictpy explain EFF005                what a rule checks and how to fix it

exit status: 0 clean, 1 problems found, 2 usage or configuration error.
configuration: [tool.strictpy] in pyproject.toml (see README).
"""
CHECK_EXAMPLES: Final = """\
examples:
  strictpy check                       the whole project
  strictpy check src/app tests         only these paths
  strictpy check --fast FILE           syntax rules only (no mypy), well under a second
  strictpy check --format json         machine-readable output on stdout
  strictpy check --format sarif        SARIF 2.1.0, for GitHub code scanning
  strictpy check --format hook FILE    agent hooks: problems on stderr, exit 2
  strictpy check --no-baseline         include problems recorded in the baseline
  strictpy check --diff origin/main    only lines this branch changed; no new suppressions
  strictpy check --fix                 apply safe fixes (adds `Final`), then report the rest
  strictpy check --fix --dry-run       show the fixes as a diff; change nothing
"""
BASELINE_EXAMPLES: Final = """\
examples:
  strictpy baseline --dry-run   show what would change, write nothing
  strictpy baseline             create the baseline, or remove entries that are fixed

An existing baseline only shrinks: new problems are never added to it.
"""


def _parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog="strictpy",
        description="Lint Python for a pure, immutable, typed core.",
        epilog=EXAMPLES,
        formatter_class=raw,
    )
    if sys.version_info >= (3, 14):
        parser.suggest_on_error = True  # "maybe you meant 'check'?" on typos
    parser.add_argument("--version", action="version", version=f"strictpy {_version()}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    check = commands.add_parser(
        "check",
        help="check files for problems",
        description="Check files for problems. With no paths, checks the whole project.",
        epilog=CHECK_EXAMPLES,
        formatter_class=raw,
    )
    check.add_argument("paths", nargs="*", metavar="PATH", help="files or directories")
    check.add_argument(
        "--format",
        choices=[f.value for f in Format],
        default=Format.TEXT.value,
        help="output format (default: text)",
    )
    check.add_argument("--fast", action="store_true", help="syntax rules only; skip mypy")
    check.add_argument(
        "--no-baseline", action="store_true", help="also report problems in the baseline"
    )
    check.add_argument(
        "--diff",
        metavar="REF",
        help="only report problems on lines changed since REF (e.g. origin/main), "
        "and new suppressions (SUP004)",
    )
    check.add_argument(
        "--fix",
        action="store_true",
        help="apply safe fixes to the problems found, then report what is left",
    )
    check.add_argument(
        "--dry-run",
        action="store_true",
        help="with --fix: print the changes as a diff; write nothing",
    )

    baseline = commands.add_parser(
        "baseline",
        help="create or shrink the baseline file",
        description="Record current problems so that only new ones fail `check`.",
        epilog=BASELINE_EXAMPLES,
        formatter_class=raw,
    )
    baseline.add_argument("paths", nargs="*", metavar="PATH", help="files or directories")
    baseline.add_argument("--fast", action="store_true", help="syntax rules only; skip mypy")
    baseline.add_argument("--dry-run", action="store_true", help="show the result; write nothing")

    zones = commands.add_parser(
        "zones",
        help="show each module's zone",
        description="Show which zone (core, kernel, shell, root) each module is in.",
    )
    zones.add_argument("paths", nargs="*", metavar="PATH", help="files or directories")
    zones.add_argument(
        "--suggest",
        action="store_true",
        help="list shell modules that are already pure and could be core (needs mypy)",
    )

    commands.add_parser("rules", help="list all rules", description="List every rule ID.")
    explain = commands.add_parser(
        "explain", help="explain one rule", description="Explain what a rule checks and why."
    )
    explain.add_argument("rule", metavar="RULE", help="a rule ID, e.g. EFF005")
    return parser


def _version() -> str:
    try:
        return importlib.metadata.version("strictpy")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"
