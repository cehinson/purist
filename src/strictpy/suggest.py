"""Suggest modules for the core zone. Core.

Everything not listed in the config is shell, so a new project gets only the shell rules.
Many of its modules may already be pure, and the call graph knows which. A module is ready
to be core if every function in it is pure, the core rules find nothing in it, and every
project module it imports can be core too (LAY001). Modules one or two functions away, or
with findings that being core would add, are listed with what stops them.
"""

import ast
import dataclasses
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, final

from strictpy.check import Analysis, findings_as_core
from strictpy.config.model import Config, Zone, is_within
from strictpy.model.diagnostics import Diagnostic
from strictpy.semantic.purity import WRAPPER, Pure, Verdict, reason_chain
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import run_syntax_rules
from strictpy.syntax.rules import lay

CORE_LAYER_RULES: Final = tuple(r for r in lay.RULES if r.meta.id in {"LAY003", "LAY004"})
"""What a module must pass to be core, besides being pure: no I/O modules, no `async`."""
CLOSE: Final = 2
"""A module with at most this many impure functions is shown as close."""
NOT_CORE: Final = frozenset({"__main__", "conftest"})


@final
@dataclass(frozen=True, slots=True)
class Candidate:
    """A shell module that could be core."""

    module: str
    functions: int
    blockers: tuple[str, ...] = ()
    """Why each impure function is impure; empty if the module is ready."""


@final
@dataclass(frozen=True, slots=True)
class Suggestion:
    ready: tuple[Candidate, ...]
    close: tuple[Candidate, ...]
    prefixes: tuple[str, ...]
    """The ready modules as `core` entries: a package when all of it is ready."""


def suggest_core(analysis: Analysis, config: Config) -> Suggestion:
    """Which shell modules could be core."""
    sources = {
        ctx.module: (source, ctx)
        for source, ctx in analysis.files
        if ctx.zone is Zone.SHELL
        and not ctx.is_test
        and ctx.module.rsplit(".", 1)[-1] not in NOT_CORE
    }
    shell = {module: ctx for module, (_, ctx) in sources.items()}
    by_module: dict[str, list[str]] = {}
    for module, node in analysis.functions:
        by_module.setdefault(module, []).append(node.fullname)
    verdicts = analysis.purity.verdicts
    pure = {
        module: _candidate(module, tuple(by_module.get(module, ())), verdicts)
        for module, ctx in shell.items()
        # Without types a module has no call graph, so nothing shows it is pure.
        if ctx.semantic is not None and _has_code(ctx) and not _layer_problems(ctx)
    }
    found = {
        module: candidate
        if candidate.blockers
        else _with_core_findings(candidate, findings_as_core(*sources[module], config))
        for module, candidate in pure.items()
    }
    ready = frozenset(m for m, c in found.items() if not c.blockers)
    every = frozenset(ctx.module for _, ctx in analysis.files)
    stays = _staying_shell(ready, shell, every)
    while stays:  # a module importing one that stays shell can't be core either (LAY001)
        ready -= stays
        stays = _staying_shell(ready, shell, every)
    close = tuple(
        c for m, c in sorted(found.items()) if m not in ready and 0 < len(c.blockers) <= CLOSE
    )
    # A package can be named as a whole only if that makes nothing else core: no test, and
    # no shell module that isn't ready. Modules already in another zone keep it.
    kept_out = frozenset(
        ctx.module
        for _, ctx in analysis.files
        if ctx.module not in ready and (ctx.is_test or ctx.zone is Zone.SHELL)
    )
    prefixes = _prefixes(ready, kept_out)
    return Suggestion(
        ready=tuple(
            found[m] for m in sorted(ready) if any(is_within(m, prefix) for prefix in prefixes)
        ),
        close=close,
        prefixes=prefixes,
    )


def _candidate(
    module: str, names: tuple[str, ...], verdicts: MappingProxyType[str, Verdict]
) -> Candidate:
    blockers = tuple(
        reason_chain(name, verdicts) for name in names if not isinstance(verdicts.get(name), Pure)
    )
    functions = sum(WRAPPER not in name for name in names)  # a wrapper is part of its decorator
    return Candidate(module, functions, blockers)


def _with_core_findings(candidate: Candidate, findings: tuple[Diagnostic, ...]) -> Candidate:
    """A pure module that would get new findings as core is close, not ready: `6 more
    findings as core: EFF004 (6)`."""
    if not findings:
        return candidate
    counts = Counter(d.rule_id for d in findings)
    shown = ", ".join(
        f"{rule} ({n})" for rule, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )
    noun = "finding" if len(findings) == 1 else "findings"
    blocker = f"{len(findings)} more {noun} as core: {shown}"
    return dataclasses.replace(candidate, blockers=(blocker,))


def _has_code(ctx: FileContext) -> bool:
    """Defines a function or class: an empty `__init__.py` says nothing about purity."""
    return any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        for node in ctx.tree.body
    )


def _layer_problems(ctx: FileContext) -> bool:
    as_core = dataclasses.replace(ctx, zone=Zone.CORE)
    return bool(run_syntax_rules(as_core, CORE_LAYER_RULES))


def _staying_shell(
    ready: frozenset[str], shell: Mapping[str, FileContext], every: frozenset[str]
) -> frozenset[str]:
    """The ready modules that import a project module that stays shell."""
    staying = frozenset(shell) - ready
    return frozenset(
        module
        for module in ready
        if any(_module_of(target, every) in staying for target in shell[module].imports.values())
    )


def _module_of(target: str, modules: frozenset[str]) -> str | None:
    """The checked module an imported name comes from: `app.x` for `app.x.f`."""
    within = tuple(m for m in modules if is_within(target, m))
    return max(within, key=len) if within else None


def _prefixes(ready: frozenset[str], kept_out: frozenset[str]) -> tuple[str, ...]:
    """The ready modules as `core` entries: the shortest package around each that holds
    none of `kept_out`. A package whose own `__init__` is ready but some submodule isn't
    has no entry: naming it would make the submodule core too."""
    found = (
        next(
            (
                prefix
                for prefix in (".".join(parts[:n]) for n in range(1, len(parts) + 1))
                if not any(is_within(m, prefix) for m in kept_out)
            ),
            None,
        )
        for parts in (module.split(".") for module in ready)
    )
    return tuple(sorted({prefix for prefix in found if prefix is not None}))


def render_suggestion(suggestion: Suggestion, core: tuple[str, ...]) -> str:
    """The text `strictpy zones --suggest` prints."""
    if not suggestion.ready and not suggestion.close:
        return "No shell module is pure yet.\n"
    lines: list[str] = []
    if suggestion.ready:
        lines.append("Ready to be core (pure, and no more findings as core):")
        lines.extend(f"  {c.module}  ({_count(c.functions)})" for c in suggestion.ready)
    if suggestion.close:
        lines.append("Close; fix these first:")
        for candidate in suggestion.close:
            lines.append(f"  {candidate.module}")
            lines.extend(f"    {blocker}" for blocker in candidate.blockers)
    if suggestion.prefixes:
        entries = ", ".join(f'"{p}"' for p in sorted({*core, *suggestion.prefixes}))
        lines.extend(("", "In [tool.strictpy]:", f"  core = [{entries}]"))
    return "\n".join(lines) + "\n"


def _count(functions: int) -> str:
    if functions == 0:
        return "classes only"
    return "1 function" if functions == 1 else f"{functions} functions"
