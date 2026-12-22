"""Command line interface. Composition root: reads config and files, wires, prints."""

from __future__ import annotations

import argparse
import difflib
import importlib.metadata
import importlib.util
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, final

from purist.catalog import KNOWN_IDS, RULES_BY_ID, rule_meta
from purist.check import (
    Source,
    UntypedCalls,
    check_sources,
    source_zone,
    with_line_text,
)
from purist.config import (
    HANDOFFS,
    Config,
    ConfigError,
    ProjectKind,
    Tool,
    handoff_note,
    removed_rule,
    ruff_note,
    unmatched_zones,
)
from purist.fixes import Fixed, fix_source
from purist.io import (
    BaselineError,
    GitError,
    Hashed,
    Listed,
    changed_lines,
    discover,
    is_installed,
    load_sources,
    module_name,
    read_recorded,
    read_ruff_config,
    write_baseline,
    write_source,
)
from purist.model import (
    Diagnostic,
    Level,
    PythonEnvironment,
    PythonNotFound,
    is_selected,
    sort_key,
    split_lines,
)
from purist.output import (
    PLAIN,
    Coverage,
    Format,
    Style,
    coverage_note,
    fixed_note,
    incomplete_note,
    render_concise,
    render_json,
    render_rule,
    render_rule_list,
    render_sarif,
    render_text,
    root_note,
    summary,
)
from purist.runner import (
    Project,
    Types,
    allowlist,
    check_project,
    load_project,
    python_environment,
    read_project_baseline,
    type_facts,
    version,
    with_inferred_io,
    without_baseline,
)
from purist.semantic import TypeFacts
from purist.suppress import (
    ChangedLines,
    Entry,
    Scope,
    entries,
    new_suppressions,
    only_changed,
    parse_suppressions,
    update,
)

EXIT_CLEAN: Final = 0
EXIT_VIOLATIONS: Final = 1
EXIT_ERROR: Final = 2


EXIT_INTERRUPTED: Final = 130
VERSION_1_PARTIAL: Final = (
    "is a version 1 baseline, which doesn't record each problem's rule, so a run that skips "
    "rules or files can't tell what it didn't check. Run `purist baseline` once on the "
    "whole project, to rewrite it as version 2."
)


def main(argv: Sequence[str] | None = None) -> int:
    """Run purist and return the process exit code."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command is None:  # as other tools do: say what there is to run
        parser.print_help()
        return EXIT_ERROR
    try:
        return _run(args)
    except KeyboardInterrupt:
        sys.stderr.write("purist: interrupted\n")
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
        sys.stderr.write("purist: --dry-run only works with --fix\n")
        return EXIT_ERROR
    match load_project(Path.cwd()):
        case ConfigError(message=message):
            sys.stderr.write(f"purist: {message}\n")
            return EXIT_ERROR
        case Project() as project:
            return _run_in(project, args)


def _run_in(project: Project, args: argparse.Namespace) -> int:
    """The commands that read the project's files."""
    root, config = project.root, project.config
    paths = tuple(Path(p) for p in args.paths) or (root,)
    missing = tuple(path for path in paths if not path.exists())
    if missing:
        sys.stderr.write(f"purist: no such file or directory: {missing[0]}\n")
        return EXIT_ERROR
    files = discover(paths, root, config)
    _warn_about_files(files, root, config, whole_project=not args.paths)
    match args.command:
        case "zones":
            sources, _ = load_sources(files, root, config)
            sys.stdout.write(
                "".join(f"{source_zone(s, config).value:7} {s.module}\n" for s in sources)
            )
            if not (config.core or config.kernel or config.composition_root):
                sys.stderr.write(NO_ZONES)
            return EXIT_CLEAN
        case "baseline":
            if config.baseline is None:  # before mypy runs, which takes a while
                sys.stderr.write(
                    'purist: set `baseline = "purist-baseline.json"` in [tool.purist] first\n'
                )
                return EXIT_ERROR
            match python_environment(project, args.python):
                case PythonNotFound(message=message):
                    sys.stderr.write(f"purist: {message}\n")
                    return EXIT_ERROR
                case PythonEnvironment() as python:
                    sources, _ = load_sources(files, root, config)
                    types = _type_facts(files, project, python)
                    sys.stderr.write(coverage_note(_coverage(types, sources, config)))
                    project = with_inferred_io(project, sources, types.python)
                    return _baseline(project, sources, types.facts, args)
        case _:
            match python_environment(project, args.python):
                case PythonNotFound(message=message):
                    sys.stderr.write(f"purist: {message}\n")
                    return EXIT_ERROR
                case PythonEnvironment() as python:
                    return _check(project, files, python, args)


def _in_diff(
    shown: tuple[Diagnostic, ...],
    sources: tuple[Source, ...],
    changed: ChangedLines,
    budget: int,
) -> tuple[Diagnostic, ...]:
    """For `--diff`: the problems on changed lines, and the suppressions added past the
    budget."""
    suppressions = tuple(
        s for source in sources for s in parse_suppressions(source.text, source.path).suppressions
    )
    added = new_suppressions(suppressions, changed, budget)
    return tuple(sorted((*only_changed(shown, changed), *added), key=sort_key))


def _warn_about_files(
    files: tuple[Path, ...], root: Path, config: Config, *, whole_project: bool
) -> None:
    """Warn when there is nothing to check, and about zone entries that name no module: a
    typo leaves the module in the shell, where the rules it was meant for don't run. Only
    for the whole project, since some paths may leave out the module an entry names."""
    if not files:
        sys.stderr.write("purist: no Python files found (check the paths and `exclude`)\n")
    if not whole_project:
        return
    modules = (module_name(file, root, config)[0] for file in files)
    sys.stderr.writelines(
        f"purist: `{setting}` entry `{entry}` matches no module; "
        "`purist zones` lists the module names\n"
        for setting, entry in unmatched_zones(config, modules)
    )


def _handoff_advice(root: Path, facts: TypeFacts | None) -> str:
    """Which checks purist leaves to ruff and mypy the project's configuration leaves off,
    and how to turn them on: one line for each tool."""
    left_off = frozenset() if facts is None else facts.left_off
    mypy = tuple(h for h in HANDOFFS if h.tool is Tool.MYPY and h.code in left_off)
    notes = (ruff_note(read_ruff_config(root)), handoff_note(mypy))
    return "".join(f"{note}\n" for note in notes if note is not None)


def _type_facts(
    files: tuple[Path, ...],
    project: Project,
    python: PythonEnvironment,
    *,
    notes: bool = True,
) -> Types:
    """Run the type tier, telling the user on stderr what kept it from running."""
    types = type_facts(files, project, python)
    if notes:
        sys.stderr.writelines(f"purist: {note}\n" for note in types.notes)
    return types


def _coverage(
    types: Types,
    sources: tuple[Source, ...],
    config: Config,
    calls: UntypedCalls | None = None,
) -> Coverage:
    """What the type tier couldn't see, so a quiet result isn't taken for a checked one:
    the share of calls with types, and the imported packages mypy can't find, by why.
    The project's own module names are left out. Nothing without the type tier."""
    facts, python = types.facts, types.python
    if facts is None or python is None:
        return Coverage(None)
    own = config.first_party | frozenset(part for s in sources for part in s.module.split("."))
    unresolved = sorted(facts.unresolved - own)
    installed = tuple(name for name in unresolved if is_installed(name, python.search_path))
    return Coverage(
        untyped_share=None if calls is None else calls.share,
        missing=tuple(name for name in unresolved if name not in installed),
        without_types=installed,
    )


def _check(
    project: Project,
    files: tuple[Path, ...],
    python: PythonEnvironment,
    args: argparse.Namespace,
    fixed: tuple[Diagnostic, ...] | None = None,
) -> int:
    """`purist check`. `fixed` is what `--fix` fixed before this run, which checks the
    fixed files again: the notes on what couldn't be checked were already given."""
    first = fixed is None
    sources, read_errors = load_sources(files, project.root, project.config)
    types = _type_facts(files, project, python, notes=first)
    inferred = with_inferred_io(project, sources, types.python)
    root, config = inferred.root, inferred.config
    whole = not args.paths
    others = _unchecked_sources(project, files) if args.fix and not whole else ()
    checked = check_project(inferred, sources, types.facts, whole_project=whole, others=others)
    coverage = _coverage(types, sources, config, checked.analysis.untyped_calls())
    if first:
        sys.stderr.write(coverage_note(coverage))
    diagnostics = (*read_errors, *checked.diagnostics)
    baseline = None if args.no_baseline else read_project_baseline(project)
    if isinstance(baseline, BaselineError):
        sys.stderr.write(f"purist: {baseline.message}\n")
        return EXIT_ERROR
    shown = without_baseline(diagnostics, sources, baseline)
    hidden = len(diagnostics) - len(shown)
    if args.diff is not None:
        match changed_lines(root, args.diff):
            case GitError(message=message):
                sys.stderr.write(f"purist: --diff {args.diff}: {message}\n")
                return EXIT_ERROR
            case ChangedLines() as changed:
                shown = _in_diff(shown, sources, changed, config.suppression_budget)
    shown = tuple(d for d in shown if is_selected(d.rule_id, args.select, args.ignore))
    if args.fix and first:
        fixes = _fixes(sources, shown)
        if args.dry_run:
            return _show_fixes(fixes)
        if fixes:
            return _write_fixes(project, files, python, fixes, args)
        fixed = ()
    told = summary(
        shown,
        RULES_BY_ID,
        baselined=None if config.baseline is None else hidden,
        tests=config.tests,
        fixed=fixed,
    )
    advice = incomplete_note(coverage)
    if not config.composition_root and config.kind is not ProjectKind.LIBRARY:
        advice = root_note(shown, {s.path: s.module for s in sources}) + advice
    said = Said(
        summary=told + advice,
        aside=(f"{fixed_note(fixed)}\n" if fixed else "") + advice,
        settings=_handoff_advice(root, types.facts),
    )
    code = _report(shown, sources, Format(args.format), said)
    return EXIT_CLEAN if args.exit_zero and code == EXIT_VIOLATIONS else code


def _unchecked_sources(project: Project, files: tuple[Path, ...]) -> tuple[Source, ...]:
    """The project's files a run on some paths doesn't check. `--fix` reads them: a constant
    one of them sets can't be `Final`."""
    checked = frozenset(files)
    rest = tuple(
        f for f in discover((project.root,), project.root, project.config) if f not in checked
    )
    sources, _ = load_sources(rest, project.root, project.config)
    return sources


@final
@dataclass(frozen=True, slots=True)
class Said:
    """What a run says besides its findings, by who reads it."""

    summary: str
    """The count and advice, where people read the findings."""
    aside: str
    """What was fixed and whether types were complete: on stderr in machine formats."""
    settings: str = ""
    """Advice on the project's ruff and mypy settings: in the full text format only."""


def _report(
    shown: tuple[Diagnostic, ...],
    sources: tuple[Source, ...],
    output_format: Format,
    said: Said,
) -> int:
    """Print the findings in `output_format`, and what `said` holds where its readers look.
    Machine formats keep stdout for the findings."""
    match output_format:
        case Format.TEXT:
            style = _style(is_terminal=sys.stdout.isatty())
            findings = render_text(with_line_text(shown, sources), style)
            sys.stdout.write(findings + said.settings + said.summary)
        case Format.CONCISE:
            concise = render_concise(shown, _style(is_terminal=sys.stdout.isatty()))
            sys.stdout.write(concise + said.summary)
        case Format.JSON:
            sys.stderr.write(said.aside)
            sys.stdout.write(render_json(shown))
        case Format.SARIF:
            sys.stderr.write(said.aside)
            sys.stdout.write(render_sarif(shown, RULES_BY_ID, version()))
        case Format.HOOK:
            if shown:
                text = render_text(with_line_text(shown, sources), PLAIN)
                sys.stderr.write(text + said.summary)
                return EXIT_ERROR
            sys.stderr.write(said.aside)
            return EXIT_CLEAN
    return EXIT_VIOLATIONS if shown else EXIT_CLEAN


def _add_python_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--python",
        metavar="PATH",
        type=Path,
        help="the project's Python interpreter or virtual environment, where its packages "
        "are installed (default: the active virtual environment, else .venv in the project)",
    )


def _rule_codes(text: str) -> tuple[str, ...]:
    """`--select` and `--ignore`: comma-separated rule IDs or prefixes, each naming at
    least one rule."""
    codes = tuple(code.strip().upper() for code in text.split(",") if code.strip())
    for code in codes:
        if not any(rule.startswith(code) for rule in KNOWN_IDS):
            message = f"no rule starts with `{code}` (`purist rules` lists them)"
            raise argparse.ArgumentTypeError(message)
    return codes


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
    return tuple((source, result) for source, result in fixed if result.fixed)


def _show_fixes(fixes: tuple[tuple[Source, Fixed], ...]) -> int:
    """`--fix --dry-run`: a unified diff on stdout; exit 1 if anything would change."""
    for source, fixed in fixes:
        sys.stdout.writelines(
            difflib.unified_diff(
                split_lines(source.text),
                split_lines(fixed.text),
                f"a/{source.path}",
                f"b/{source.path}",
            )
        )
    count = sum(len(result.fixed) for _, result in fixes)
    sys.stderr.write(f"Would fix {_plural(count, 'problem')} in {_plural(len(fixes), 'file')}.\n")
    return EXIT_VIOLATIONS if fixes else EXIT_CLEAN


def _write_fixes(
    project: Project,
    files: tuple[Path, ...],
    python: PythonEnvironment,
    fixes: tuple[tuple[Source, Fixed], ...],
    args: argparse.Namespace,
) -> int:
    """Write the fixed files, then check again and report what is left: line numbers
    move, and a fix can uncover another problem."""
    for source, result in fixes:
        error = write_source(project.root / source.path, result.text)
        if error is not None:
            sys.stderr.write(f"purist: {error}\n")
            return EXIT_ERROR
    fixed = tuple(diagnostic for _, result in fixes for diagnostic in result.fixed)
    return _check(project, files, python, args, fixed)


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _baseline(
    project: Project,
    sources: tuple[Source, ...],
    facts: TypeFacts | None,
    args: argparse.Namespace,
) -> int:
    """`purist baseline`: record the problems found now. An existing baseline only drops
    fixed problems unless `--add`; otherwise new ones are listed and the exit status is 1.
    Problems this run didn't look for stay as they were."""
    config = project.config
    assert config.baseline is not None  # checked before the type tier runs
    scope = _scope(sources, facts, whole_project=not args.paths)
    match _recorded(project.root / config.baseline, config.baseline, scope, sources):
        case BaselineError(message=message):
            sys.stderr.write(f"purist: {message}\n")
            return EXIT_ERROR
        case _Recorded() as recorded:
            return _rewrite(project, sources, facts, args, recorded)


def _rewrite(
    project: Project,
    sources: tuple[Source, ...],
    facts: TypeFacts | None,
    args: argparse.Namespace,
    recorded: _Recorded,
) -> int:
    """Write the next baseline, and say what changed."""
    root, config = project.root, project.config
    dry_run, add = args.dry_run, args.add
    assert config.baseline is not None
    path, name = root / config.baseline, config.baseline
    existing, unchecked = recorded.fingerprints, recorded.unchecked
    found = check_sources(
        sources,
        config,
        facts,
        allowlist=allowlist(config, facts),
        whole_project=not args.paths,
    )
    located = with_line_text(found, sources)
    result = update(entries(located), existing, add=add, unchecked=unchecked)
    if not dry_run:
        error = write_baseline(path, result.entries)
        if error is not None:
            sys.stderr.write(f"purist: {error.message}\n")
            return EXIT_ERROR
    said: list[str] = []
    if existing is None:
        verb = "Would write" if dry_run else "Wrote"
        said.append(f"{verb} {_plural(len(result.entries), 'problem')} to {name}.")
    if result.removed:
        verb = "Would remove" if dry_run else "Removed"
        said.append(f"{verb} {_plural(result.removed, 'fixed problem')} from {name}.")
    if result.new and add:
        verb = "Would add" if dry_run else "Added"
        said.append(f"{verb} {_plural(len(result.new), 'new problem')} to {name}.")
    if not said and not result.new:
        said.append(f"{name} is up to date: {_plural(len(result.entries), 'problem')}.")
    if result.kept:
        said.append(f"Kept {_plural(result.kept, 'problem')} this run didn't check.")
    sys.stdout.writelines(f"{line}\n" for line in said)
    if not result.new or add:
        return EXIT_CLEAN
    unrecorded = without_baseline(found, sources, existing)
    them = "it" if len(unrecorded) == 1 else "them"
    sys.stdout.write(
        ("\n" if said else "")
        + f"{_plural(len(unrecorded), 'new problem')} not in {name}. Fix {them}, or run "
        f"`purist baseline --add` to accept {them}:\n" + render_concise(unrecorded, PLAIN)
    )
    return EXIT_VIOLATIONS


@final
@dataclass(frozen=True, slots=True)
class _Recorded:
    """An existing baseline, as `purist baseline` updates it."""

    fingerprints: frozenset[str] | None
    """None when there is no baseline file yet."""
    unchecked: tuple[Entry, ...]
    """Its problems the run won't look for."""


def _recorded(
    path: Path, name: str, scope: Scope, sources: tuple[Source, ...]
) -> _Recorded | BaselineError:
    """The baseline's fingerprints (None without a file), and its problems this run won't
    look for. A version 1 file records no rules, so only a whole run can update it."""
    match read_recorded(path):
        case BaselineError() as error:
            return error
        case None:
            return _Recorded(None, ())
        case Hashed(fingerprints=found):
            if scope.is_whole(s.path for s in sources):
                return _Recorded(found, ())
            return BaselineError(f"{name} {VERSION_1_PARTIAL}")
        case Listed(entries=listed):
            unchecked = tuple(e for e in listed if not scope.covers(e))
            return _Recorded(frozenset(e.fingerprint for e in listed), unchecked)


def _scope(sources: tuple[Source, ...], facts: TypeFacts | None, *, whole_project: bool) -> Scope:
    """What this run checks: the rules that need types ran only on the files mypy typed."""
    typed_rules = frozenset(
        meta.id for meta in RULES_BY_ID.values() if meta.level is not Level.SYNTAX
    )
    typed_paths = frozenset(
        s.path for s in sources if facts is not None and s.module in facts.modules
    )
    paths = None if whole_project else frozenset(s.path for s in sources)
    project_rules = frozenset(meta.id for meta in RULES_BY_ID.values() if meta.whole_project)
    return Scope(typed_rules, typed_paths, paths, project_rules)


def _serve() -> int:
    """`purist server`: the language server, if its extra is installed."""
    if importlib.util.find_spec("pygls") is None:
        sys.stderr.write(
            "purist: the language server needs pygls; install purist with the `lsp` extra\n"
        )
        return EXIT_ERROR
    from purist.lsp.server import serve  # noqa: PLC0415 (pygls is optional)

    serve()
    return EXIT_CLEAN


def _explain(rule_id: str) -> int:
    meta = rule_meta(rule_id)
    if meta is None:
        removed = removed_rule(rule_id)
        why = (
            f"unknown rule `{rule_id}` (see `purist rules`)"
            if removed is None
            else f"`{rule_id.upper()}` is no longer a rule: {removed}"
        )
        sys.stderr.write(f"purist: {why}\n")
        return EXIT_ERROR
    sys.stdout.write(render_rule(meta))
    return EXIT_CLEAN


NO_ZONES: Final = (
    "purist: no zones are set, so every module is shell. Name the packages that hold "
    'your domain logic in [tool.purist], e.g. `core = ["myapp.domain"]`, and the module '
    'that wires the app as `composition_root = ["myapp.main"]`.\n'
)
EXAMPLES: Final = """\
examples:
  purist check                         check the whole project (syntax + type rules)
  purist check --format hook FILE      for agent hooks: problems on stderr, exit 2
  purist baseline                      record existing problems so only new ones fail
  purist explain EFF005                what a rule checks and how to fix it

exit status: 0 clean, 1 problems found, 2 usage or configuration error.
  With --format hook, problems exit 2, which agent hooks read as "show this to the agent".
configuration: [tool.purist] in pyproject.toml (see README).
"""
CHECK_EXAMPLES: Final = """\
examples:
  purist check                       the whole project
  purist check src/app tests         only these paths
  purist check --format json         machine-readable output on stdout
  purist check --format sarif        SARIF 2.1.0, for GitHub code scanning
  purist check --format hook FILE    agent hooks: problems on stderr, exit 2
  purist check --no-baseline         include problems recorded in the baseline
  purist check --select EFF,MOD002   only these rules (IDs or prefixes); --ignore leaves out
  purist check --diff origin/main    only lines this branch changed; no new suppressions
  purist check --fix                 apply safe fixes (`Final`, unused suppressions, ...)
  purist check --fix --dry-run       show the fixes as a diff; change nothing
  purist check --python ../env       types from another environment's packages
"""
BASELINE_EXAMPLES: Final = """\
examples:
  purist baseline             create the baseline, or remove problems that are fixed
  purist baseline --add       also accept the new problems
  purist baseline --dry-run   show what would change, write nothing

An existing baseline only drops fixed problems. New problems are listed, and added
only with --add.
"""


def _parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog="purist",
        description="Lint Python for a pure, immutable, typed core.",
        epilog=EXAMPLES,
        formatter_class=raw,
    )
    if sys.version_info >= (3, 14):
        parser.suggest_on_error = True  # "maybe you meant 'check'?" on typos
    parser.add_argument("--version", action="version", version=f"purist {version()}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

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
    _add_python_argument(check)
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
        "--select",
        metavar="RULES",
        type=_rule_codes,
        default=(),
        help="only these rules: IDs or prefixes, comma-separated (e.g. EFF,MOD002)",
    )
    check.add_argument(
        "--ignore",
        metavar="RULES",
        type=_rule_codes,
        default=(),
        help="leave out these rules: IDs or prefixes, comma-separated",
    )
    check.add_argument(
        "--exit-zero", action="store_true", help="exit 0 even when there are problems"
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
    _add_python_argument(baseline)
    baseline.add_argument("--dry-run", action="store_true", help="show the result; write nothing")
    baseline.add_argument(
        "--add", action="store_true", help="add new problems to an existing baseline"
    )

    zones = commands.add_parser(
        "zones",
        help="show each module's zone",
        description="Show which zone (core, kernel, shell, root) each module is in.",
    )
    zones.add_argument("paths", nargs="*", metavar="PATH", help="files or directories")

    server = commands.add_parser(
        "server",
        help="run the language server, for editors",
        description="Speak the Language Server Protocol on stdin and stdout, so an editor "
        "shows purist's findings and fixes as you work. Each project is checked against "
        "the active virtual environment, else its `.venv`. Needs `purist[lsp]`.",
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
