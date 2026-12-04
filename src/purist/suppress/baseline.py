"""Baseline: known violations recorded by fingerprint, so only new ones fail. Core.

A fingerprint is the rule, the file, and the whitespace-normalized source line, plus an
occurrence count for identical lines. It does not use line numbers, so it survives
unrelated edits above the violation. Each entry also records the rule, the file and the
message, for people reading the file or a change to it; matching uses only the fingerprint.
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, final

from purist.model.diagnostics import Diagnostic

FORMAT_VERSION: Final = 2
"""Version 2 lists each problem; version 1 listed only fingerprints, and is still read."""

type Located = tuple[Diagnostic, str]
"""A diagnostic with the text of its source line."""


def fingerprints(items: Iterable[Located]) -> tuple[str, ...]:
    """One fingerprint per diagnostic, in order."""
    seen: dict[str, int] = {}
    result: list[str] = []
    for diagnostic, line_text in items:
        base = _base(diagnostic, line_text)
        count = seen.get(base, 0)
        seen[base] = count + 1
        result.append(f"{base}:{count}")
    return tuple(result)


def new_violations(items: tuple[Located, ...], baseline: frozenset[str]) -> tuple[Diagnostic, ...]:
    """Diagnostics whose fingerprint is not in the baseline."""
    return tuple(
        diagnostic
        for (diagnostic, _), fingerprint in zip(items, fingerprints(items), strict=True)
        if fingerprint not in baseline
    )


@final
@dataclass(frozen=True, slots=True)
class Entry:
    """One recorded problem."""

    rule: str
    path: str
    message: str
    fingerprint: str


def entries(items: tuple[Located, ...]) -> tuple[Entry, ...]:
    """One entry per diagnostic, in order."""
    return tuple(
        Entry(diagnostic.rule_id, diagnostic.span.path, diagnostic.what, fingerprint)
        for (diagnostic, _), fingerprint in zip(items, fingerprints(items), strict=True)
    )


@final
@dataclass(frozen=True, slots=True)
class Scope:
    """What a run checked, so `purist baseline` can tell a fixed problem from one the run
    didn't look for: `--fast` skips the rules that need types, mypy may skip files or not
    run, and a run given paths checks only those."""

    typed_rules: frozenset[str]
    """The rules that need types."""
    typed_paths: frozenset[str]
    """The files the rules that need types ran on."""
    paths: frozenset[str] | None = None
    """The files checked; None for the whole project, where a file that's gone (deleted or
    excluded) has nothing left to record."""
    project_rules: frozenset[str] = frozenset()
    """The rules that need the whole project, which a run given paths doesn't run."""

    def covers(self, entry: Entry) -> bool:
        """Whether this run would have found the recorded problem again."""
        if self.paths is not None and entry.rule in self.project_rules:
            return False
        checked = self.paths is None or entry.path in self.paths
        return checked and (entry.rule not in self.typed_rules or entry.path in self.typed_paths)

    def is_whole(self, paths: Iterable[str]) -> bool:
        """Whether every rule ran on every one of `paths`, the project's files."""
        return self.paths is None and all(p in self.typed_paths for p in paths)


@final
@dataclass(frozen=True, slots=True)
class Update:
    """What `purist baseline` does to the file."""

    entries: tuple[Entry, ...]
    """The baseline to write."""
    removed: int
    """Recorded problems that are fixed now."""
    new: tuple[Entry, ...]
    """Problems an existing baseline doesn't record: added with `add`, left out without."""
    kept: int = 0
    """Recorded problems this run didn't check, kept as they were."""


def update(
    current: tuple[Entry, ...],
    existing: frozenset[str] | None,
    *,
    add: bool,
    unchecked: tuple[Entry, ...] = (),
) -> Update:
    """The next baseline. A new baseline takes every problem. An existing one drops the
    fixed ones, and takes new ones only with `add`: new problems are for fixing, so
    accepting one is a choice. `unchecked` are recorded problems the run didn't look for:
    they aren't fixed, so they stay."""
    if existing is None:
        return Update(current, 0, ())
    found = frozenset(entry.fingerprint for entry in current)
    held = tuple(e for e in unchecked if e.fingerprint not in found)
    new = tuple(entry for entry in current if entry.fingerprint not in existing)
    recorded = current if add else tuple(e for e in current if e.fingerprint in existing)
    removed = existing - found - frozenset(e.fingerprint for e in held)
    return Update((*recorded, *held), len(removed), new, len(held))


def render(recorded: Iterable[Entry]) -> str:
    """The baseline file's contents: problems by file, so a change to it reads well."""
    problems = [
        {"rule": e.rule, "path": e.path, "message": e.message, "fingerprint": e.fingerprint}
        for e in sorted(recorded, key=lambda e: (e.path, e.rule, e.message, e.fingerprint))
    ]
    return json.dumps({"version": FORMAT_VERSION, "problems": problems}, indent=2) + "\n"


def _base(diagnostic: Diagnostic, line_text: str) -> str:
    key = f"{diagnostic.rule_id}|{diagnostic.span.path}|{' '.join(line_text.split())}"
    return hashlib.sha256(key.encode()).hexdigest()[:20]
