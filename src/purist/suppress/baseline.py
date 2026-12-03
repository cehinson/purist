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
class Update:
    """What `purist baseline` does to the file."""

    entries: tuple[Entry, ...]
    """The baseline to write."""
    removed: int
    """Recorded problems that are fixed now."""
    new: tuple[Entry, ...]
    """Problems an existing baseline doesn't record: added with `add`, left out without."""


def update(current: tuple[Entry, ...], existing: frozenset[str] | None, *, add: bool) -> Update:
    """The next baseline. A new baseline takes every problem. An existing one drops the
    fixed ones, and takes new ones only with `add`: new problems are for fixing, so
    accepting one is a choice."""
    if existing is None:
        return Update(current, 0, ())
    found = frozenset(entry.fingerprint for entry in current)
    new = tuple(entry for entry in current if entry.fingerprint not in existing)
    kept = current if add else tuple(e for e in current if e.fingerprint in existing)
    return Update(kept, len(existing - found), new)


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
