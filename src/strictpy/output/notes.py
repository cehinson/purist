"""What a run says besides its findings: how much it could check, and a summary that
leads to the next step. Core."""

from collections import Counter
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final

from strictpy.config.model import is_test_path
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import RuleMeta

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


def summary(
    diagnostics: Sequence[Diagnostic],
    rules: Mapping[str, RuleMeta],
    *,
    baselined: int = 0,
    has_baseline: bool = True,
    tests: tuple[str, ...] = (),
) -> str:
    """How the check went: one line, and above `TABLE_FROM` findings a table by rule with
    where each clusters in test code, and what to do next. `tests` is the `tests`
    setting."""
    hidden = f" ({baselined:,} more in the baseline)" if baselined else ""
    found = len(diagnostics)
    if found == 0:
        return f"All checks passed.{hidden}\n"
    files = len({d.span.path for d in diagnostics})
    fixable = sum(d.autofix is not None for d in diagnostics)
    noun = "problem" if found == 1 else "problems"
    where = "" if files == 1 else f" in {files:,} files"
    fixes = f" [*] {fixable:,} fixable with `strictpy check --fix`." if fixable else ""
    head = f"Found {found:,} {noun}{where}.{hidden}{fixes}\n"
    if found <= TABLE_FROM:
        return head
    by_rule: dict[str, list[Diagnostic]] = {}
    for diagnostic in diagnostics:
        by_rule.setdefault(diagnostic.rule_id, []).append(diagnostic)
    ranked = sorted(by_rule.items(), key=lambda item: (-len(item[1]), item[0]))
    rows = "".join(_row(rule, found_here, rules.get(rule), tests) for rule, found_here in ranked)
    start = (
        ""
        if has_baseline
        else " To start from here and see only new problems, set `baseline` in "
        "[tool.strictpy] and run `strictpy baseline`."
    )
    return f"{head}\n{rows}\n`strictpy explain RULE` says why and how to fix.{start}\n"


def _row(
    rule: str, found: Sequence[Diagnostic], meta: RuleMeta | None, tests: tuple[str, ...]
) -> str:
    title = "" if meta is None else meta.title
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


def coverage_note(
    *,
    untyped_share: float | None,
    missing: Sequence[str],
    without_types: Sequence[str],
) -> str:
    """One note on what the type tier could not see: the share of calls it has types for,
    and the imported packages mypy can't find. Empty when there is nothing worth saying."""
    shares = untyped_share is not None and untyped_share >= UNTYPED_SHOWN
    if not shares and not missing and not without_types:
        return ""
    parts: list[str] = []
    if untyped_share is not None and shares:
        parts.append(f"types for {1 - untyped_share:.0%} of calls.")
    if missing:
        parts.append(f"mypy can't find {_count(missing, 'imported package')}: {_names(missing)}.")
    if without_types:
        parts.append(
            f"{_count(without_types, 'package')} installed without type information: "
            f"{_names(without_types)} (add their stubs, `types-...`)."
        )
    parts.append("Install the project's dependencies where strictpy runs to check the rest.")
    return "strictpy: " + " ".join(parts) + "\n"


def _count(names: Sequence[str], noun: str) -> str:
    return f"1 {noun}" if len(names) == 1 else f"{len(names)} {noun}s"


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(names[:NAMES_SHOWN])
    return f"{shown}, …" if len(names) > NAMES_SHOWN else shown
