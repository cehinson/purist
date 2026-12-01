"""Command line interface. Composition root: reads config and files, wires, prints."""

import argparse
import difflib
import importlib.metadata
import importlib.util
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from strictpy.catalog import RULES_BY_ID, rule_meta
from strictpy.check import (
    Source,
    UntypedCalls,
    analyze_sources,
    check_sources,
    source_zone,
    with_line_text,
)
from strictpy.config.model import Config, ConfigError
from strictpy.fixes import Fixed, fix_source
from strictpy.io.baseline_file import BaselineError, read_baseline, write_baseline
from strictpy.io.files import discover, load_sources, write_source
from strictpy.io.git import GitError, changed_lines
from strictpy.model.diagnostics import Diagnostic, sort_key
from strictpy.output.formats import (
    PLAIN,
    Format,
    Style,
    render_concise,
    render_json,
    render_rule,
    render_rule_list,
    render_sarif,
    render_text,
)
from strictpy.output.notes import coverage_note, summary
from strictpy.runner import (
    Project,
    allowlist,
    check_project,
    load_project,
    read_project_baseline,
    type_facts,
    version,
    with_inferred_io,
    without_baseline,
)
from strictpy.semantic.facts import TypeFacts
from strictpy.suggest import render_suggestion, suggest_core
from strictpy.suppress.baseline import fingerprints, shrink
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
        case "server":
            return _serve()
        case _:
            pass
    if args.command == "check" and args.dry_run and not args.fix:
        sys.stderr.write("strictpy: --dry-run only works with --fix\n")
        return EXIT_ERROR
    project = load_project(Path.cwd())
    if isinstance(project, ConfigError):
        sys.stderr.write(f"strictpy: {project.message}\n")
        return EXIT_ERROR
    root, config = project.root, project.config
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
            return _suggest(project, files, sources)
        case "zones":
            sys.stdout.write(
                "".join(f"{source_zone(s, config).value:7} {s.module}\n" for s in sources)
            )
            return EXIT_CLEAN
        case "baseline":
            facts = _type_facts(files, project, fast=args.fast)
            _note_coverage(facts, sources, config)
            project = with_inferred_io(project, sources, fast=facts is None)
            return _baseline(project, sources, facts, dry_run=args.dry_run)
        case _:
            facts = _type_facts(files, project, fast=args.fast)
            project = with_inferred_io(project, sources, fast=facts is None)
            return _check(project, sources=sources, read_errors=read_errors, facts=facts, args=args)


def _suggest(project: Project, files: tuple[Path, ...], sources: tuple[Source, ...]) -> int:
    """`strictpy zones --suggest`: the shell modules that could be core. Purity needs the
    call graph, so this needs the type tier."""
    facts = _type_facts(files, project, fast=False)
    if facts is None:
        sys.stderr.write("strictpy: --suggest needs mypy, to tell which functions are pure\n")
        return EXIT_ERROR
    project = with_inferred_io(project, sources, fast=False)
    config = project.config
    analysis = analyze_sources(sources, config, facts, allowlist(config, facts))
    _note_coverage(facts, sources, config, analysis.untyped_calls())
    sys.stdout.write(render_suggestion(suggest_core(analysis, config), config.core))
    return EXIT_CLEAN


def _type_facts(files: tuple[Path, ...], project: Project, *, fast: bool) -> TypeFacts | None:
    """Run the type tier, telling the user on stderr what kept it from running."""
    types = type_facts(files, project, fast=fast)
    sys.stderr.writelines(f"strictpy: {note}\n" for note in types.notes)
    return types.facts


def _note_coverage(
    facts: TypeFacts | None,
    sources: tuple[Source, ...],
    config: Config,
    calls: UntypedCalls | None = None,
) -> None:
    """Say what the type tier couldn't see, so a quiet result isn't taken for a checked
    one: the share of calls it has types for, and the imported packages mypy can't find,
    split by why. Names that are the project's own modules (test fixtures put on the path
    by the tests) are no package anyone can install."""
    if facts is None:
        return
    own = config.first_party | frozenset(part for s in sources for part in s.module.split("."))
    unresolved = sorted(facts.unresolved - own)
    installed = tuple(name for name in unresolved if importlib.util.find_spec(name) is not None)
    sys.stderr.write(
        coverage_note(
            untyped_share=None if calls is None else calls.share,
            missing=tuple(name for name in unresolved if name not in installed),
            without_types=installed,
        )
    )


def _check(
    project: Project,
    *,
    sources: tuple[Source, ...],
    read_errors: tuple[Diagnostic, ...],
    facts: TypeFacts | None,
    args: argparse.Namespace,
) -> int:
    root, config = project.root, project.config
    checked = check_project(project, sources, facts)
    _note_coverage(facts, sources, config, checked.analysis.untyped_calls())
    diagnostics = (*read_errors, *checked.diagnostics)
    baseline = None if args.no_baseline else read_project_baseline(project)
    if isinstance(baseline, BaselineError):
        sys.stderr.write(f"strictpy: {baseline.message}\n")
        return EXIT_ERROR
    shown = without_baseline(diagnostics, sources, baseline)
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
    told = summary(
        shown,
        RULES_BY_ID,
        baselined=hidden,
        has_baseline=config.baseline is not None,
        tests=config.tests,
    )
    output_format = Format(args.format)
    match output_format:
        case Format.TEXT:
            style = _style(is_terminal=sys.stdout.isatty())
            sys.stdout.write(render_text(with_line_text(shown, sources), style) + told)
        case Format.CONCISE:
            sys.stdout.write(render_concise(shown, _style(is_terminal=sys.stdout.isatty())) + told)
        case Format.JSON:
            sys.stdout.write(render_json(shown))
        case Format.SARIF:
            sys.stdout.write(render_sarif(shown, RULES_BY_ID, version()))
        case Format.HOOK:
            if shown:
                sys.stderr.write(render_text(with_line_text(shown, sources), PLAIN) + told)
                return EXIT_ERROR
            return EXIT_CLEAN
    return EXIT_VIOLATIONS if shown else EXIT_CLEAN


def _style(*, is_terminal: bool) -> Style:
    """Color for a terminal, unless `NO_COLOR` is set; `FORCE_COLOR` turns it on anyway
    (https://no-color.org, https://force-color.org)."""
    if os.environ.get("NO_COLOR"):
        return PLAIN
    return Style(color=bool(os.environ.get("FORCE_COLOR")) or is_terminal)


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
    project: Project,
    sources: tuple[Source, ...],
    facts: TypeFacts | None,
    *,
    dry_run: bool,
) -> int:
    root, config = project.root, project.config
    if config.baseline is None:
        sys.stderr.write('strictpy: set `baseline = "<file>"` in [tool.strictpy] first\n')
        return EXIT_ERROR
    path = root / config.baseline
    existing = read_baseline(path)
    if isinstance(existing, BaselineError):
        sys.stderr.write(f"strictpy: {existing.message}\n")
        return EXIT_ERROR
    found = check_sources(sources, config, facts, allowlist=allowlist(config, facts))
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


def _serve() -> int:
    """`strictpy server`: the language server, if its extra is installed."""
    if importlib.util.find_spec("pygls") is None:
        sys.stderr.write(
            "strictpy: the language server needs pygls: `pip install 'strictpy[lsp]'`\n"
        )
        return EXIT_ERROR
    from strictpy.lsp.server import serve  # noqa: PLC0415 (pygls is optional)

    serve()
    return EXIT_CLEAN


def _explain(rule_id: str) -> int:
    meta = rule_meta(rule_id)
    if meta is None:
        sys.stderr.write(f"strictpy: unknown rule `{rule_id}` (see `strictpy rules`)\n")
        return EXIT_ERROR
    sys.stdout.write(render_rule(meta))
    return EXIT_CLEAN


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
  strictpy check --fix                 apply safe fixes (`Final`, unused suppressions, ...)
  strictpy check --fix --dry-run       show the fixes as a diff; change nothing
  strictpy server                      the language server, for editors (`strictpy[lsp]`)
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
    parser.add_argument("--version", action="version", version=f"strictpy {version()}")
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

    server = commands.add_parser(
        "server",
        help="run the language server, for editors",
        description="Speak the Language Server Protocol on stdin and stdout, so an editor "
        "shows strictpy's findings and fixes as you work. Run it from the project's "
        "environment, so mypy sees the project's packages. Needs `strictpy[lsp]`.",
    )
    server.add_argument(
        "--stdio", action="store_true", help="use stdin and stdout (the default and only way)"
    )

    commands.add_parser("rules", help="list all rules", description="List every rule ID.")
    explain = commands.add_parser(
        "explain", help="explain one rule", description="Explain what a rule checks and why."
    )
    explain.add_argument("rule", metavar="RULE", help="a rule ID, e.g. EFF005")
    return parser
