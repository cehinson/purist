"""What a run says besides its findings: how much it could check, and a summary that
leads to the next step. Core."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from purist.config.model import is_test_path
from purist.model.diagnostics import Diagnostic
from purist.model.rules import MYPY_RULE_ID, MYPY_TITLE, RuleMeta

TABLE_FROM: Final = 20
"""Above this many findings, the run ends with a table by rule."""
CLUSTER_SHARE: Final = 0.5
CLUSTER_FROM: Final = 20
"""A rule's findings cluster in a folder of test code when it holds at least half of them,
and there are at least this many."""
UNTYPED_SHOWN: Final = 0.05
"""Below this share of untyped calls, saying so would be noise: a few calls on lines the
backend skips, or values typed `Any` on purpose."""
NAMES_SHOWN: Final = 8
DI001_ID: Final = "DI001"
ROOT_SHARE: Final = 0.5
ROOT_FROM: Final = 3
"""With no `composition_root`, a module is named as the likely root when it holds at least
half of DI001's findings, and at least this many."""


def summary(
    diagnostics: Sequence[Diagnostic],
    rules: Mapping[str, RuleMeta],
    *,
    baselined: int | None = 0,
    tests: tuple[str, ...] = (),
    fixed: Sequence[Diagnostic] | None = None,
) -> str:
    """How the check went: one line, and above `TABLE_FROM` findings a table by rule with
    where each clusters in test code before it, and what to do next after it. `baselined`
    is how many findings the baseline hides, and None without a baseline. `tests` is the
    `tests` setting. `fixed` is what `--fix` fixed, and None when it didn't run: the line then
    starts with the fixes, and `diagnostics` are what remains."""
    hidden = f" ({baselined:,} more in the baseline)" if baselined else ""
    done = f"{fixed_note(fixed)} " if fixed else ""
    found = len(diagnostics)
    if found == 0:
        return f"{done}All checks passed.{hidden}\n"
    files = len({d.span.path for d in diagnostics})
    fixable = sum(d.autofix is not None for d in diagnostics)
    where = "" if files == 1 else f" in {files:,} files"
    if done:
        remain = "remains" if found == 1 else "remain"
        told = f"{done}{_amount(found, 'problem')} {remain}{where}."
    else:
        told = f"Found {_amount(found, 'problem')}{where}."
    if fixable:
        fixes = f" [*] {fixable:,} fixable with `purist check --fix`."
    else:
        fixes = " None can be fixed automatically." if fixed is not None and not fixed else ""
    head = f"{told}{hidden}{fixes}\n"
    if found <= TABLE_FROM:
        return head
    by_rule: dict[str, list[Diagnostic]] = {}
    for diagnostic in diagnostics:
        by_rule.setdefault(diagnostic.rule_id, []).append(diagnostic)
    ranked = sorted(by_rule.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = "".join(_row(rule, found_here, rules.get(rule), tests) for rule, found_here in ranked)
    start = (
        ""
        if baselined is not None
        else " To start from here and see only new problems, set `baseline` in "
        "[tool.purist] and run `purist baseline`."
    )
    # The table, then the count: the count is what people read last, as with ruff.
    return f"{rows}\n{head}`purist explain RULE` says why and how to fix.{start}\n"


def root_note(diagnostics: Sequence[Diagnostic], modules: Mapping[str, str]) -> str:
    """For a project with no `composition_root`, where DI001 reports every place that
    builds a service: what to set, once, instead of with each finding. When most of the
    findings are in one module, that module is likely the root, so the note names it.
    `modules` maps each path to its module name."""
    paths = Counter(d.span.path for d in diagnostics if d.rule_id == DI001_ID)
    found = sum(paths.values())
    if not found:
        return ""
    library = 'For a library, whose users build its objects, set `kind = "library"`.'
    path, most = paths.most_common(1)[0]
    module = modules.get(path)
    if module is None or most < ROOT_SHARE * found or most < ROOT_FROM:
        return (
            f"No `composition_root` is set, so DI001 reports every place that builds a "
            f"service. Set it to the module that builds the app's objects. {library}\n"
        )
    return (
        f"{most:,} of {found:,} DI001 findings are in {module}. If it builds the app's "
        f'objects, set `composition_root = ["{module}"]` in [tool.purist]. {library}\n'
    )


def fixed_note(fixed: Sequence[Diagnostic]) -> str:
    """`Fixed 3 problems in 2 files: MOD002 (2), SUP001 (1).` `fixed` is not empty."""
    files = len({d.span.path for d in fixed})
    by_rule = Counter(d.rule_id for d in fixed)
    rules = ", ".join(
        f"{rule} ({n:,})" for rule, n in sorted(by_rule.items(), key=lambda i: (-i[1], i[0]))
    )
    where = f" in {_amount(files, 'file')}"
    return f"Fixed {_amount(len(fixed), 'problem')}{where}: {rules}."


def _row(
    rule: str, found: Sequence[Diagnostic], meta: RuleMeta | None, tests: tuple[str, ...]
) -> str:
    title = meta.title if meta is not None else MYPY_TITLE if rule == MYPY_RULE_ID else ""
    fixable = sum(d.autofix is not None for d in found)
    notes = (
        *(("all fixable",) if fixable == len(found) else ()),
        *((f"{fixable:,} fixable",) if 0 < fixable < len(found) else ()),
        *_cluster(found, tests),
    )
    note = f"  {', '.join(notes)}" if notes else ""
    return f"  {rule:7} {len(found):6,}  {title:42}{note}".rstrip() + "\n"


def _folders(found: Sequence[Diagnostic]) -> MappingProxyType[str, int]:
    """How many findings each folder holds, counting every folder up the path."""
    folders: Counter[str] = Counter()
    for diagnostic in found:
        parts = diagnostic.span.path.split("/")[:-1]
        folders.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
    return MappingProxyType(folders)


def _cluster(found: Sequence[Diagnostic], tests: tuple[str, ...]) -> tuple[str, ...]:
    """`475 in tests/exceptions/source/`: the deepest folder of test code holding at least
    half of a rule's findings. A rule that still runs in tests and piles up in one folder
    there is usually looking at scripts or data the tests use, which belong in `exclude`.
    Production folders get no note: that a rule's findings are in the package says
    nothing."""
    if len(found) < CLUSTER_FROM:
        return ()
    deepest = max(
        (
            (folder.count("/"), count, folder)
            for folder, count in _folders(found).items()
            if count >= CLUSTER_SHARE * len(found) and is_test_path(f"{folder}/_", tests)
        ),
        default=None,
    )
    return () if deepest is None else (f"{deepest[1]:,} in {deepest[2]}/",)


@final
@dataclass(frozen=True, slots=True)
class Coverage:
    """What the type tier could not see."""

    untyped_share: float | None
    """The share of calls with no known target; None when not measured."""
    missing: tuple[str, ...] = ()
    """Imported packages mypy can't find."""
    without_types: tuple[str, ...] = ()
    """Imported packages installed without type information."""

    @property
    def shown_share(self) -> float | None:
        """The share of calls with types, when few enough have them to say so."""
        if self.untyped_share is None or self.untyped_share < UNTYPED_SHOWN:
            return None
        return 1 - self.untyped_share

    @property
    def complete(self) -> bool:
        return self.shown_share is None and not self.missing and not self.without_types


def coverage_note(coverage: Coverage) -> str:
    """The note at the start of a run on what the type tier could not see: the share of
    calls it has types for, and the imported packages mypy can't find, by name. Empty when
    there is nothing worth saying."""
    if coverage.complete:
        return ""
    share, missing, without_types = (
        coverage.shown_share,
        coverage.missing,
        coverage.without_types,
    )
    parts: list[str] = []
    if share is not None:
        parts.append(f"types for {share:.0%} of calls.")
    if missing:
        parts.append(f"mypy can't find {_count(missing, 'imported package')}: {_names(missing)}.")
    if without_types:
        parts.append(
            f"{_count(without_types, 'package')} installed without type information: "
            f"{_names(without_types)} (add their stubs, `types-...`)."
        )
    parts.append(
        "Install the project's dependencies in its environment (or point `--python` at "
        "one that has them) to check the rest."
    )
    return "purist: " + " ".join(parts) + "\n"


def incomplete_note(coverage: Coverage) -> str:
    """The reminder at the end of a run that types were incomplete, so the result is: the
    note at the start has scrolled away by then. Empty when types were complete."""
    if coverage.complete:
        return ""
    parts: list[str] = []
    if coverage.shown_share is not None:
        parts.append(f"types for {coverage.shown_share:.0%} of calls")
    if coverage.missing:
        parts.append(f"mypy can't find {_count(coverage.missing, 'package')}")
    if coverage.without_types:
        parts.append(f"{_count(coverage.without_types, 'package')} without types")
    return (
        f"Results may be incomplete ({', '.join(parts)}). Install the project's "
        "dependencies in its environment to check everything.\n"
    )


def _count(names: Sequence[str], noun: str) -> str:
    return f"1 {noun}" if len(names) == 1 else f"{len(names)} {noun}s"


def _amount(n: int, noun: str) -> str:
    """`1 problem`, `1,204 problems`."""
    return f"1 {noun}" if n == 1 else f"{n:,} {noun}s"


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(names[:NAMES_SHOWN])
    return f"{shown}, …" if len(names) > NAMES_SHOWN else shown
