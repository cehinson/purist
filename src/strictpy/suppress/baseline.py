"""Baseline: known violations recorded by fingerprint, so only new ones fail. Core.

A fingerprint is the rule, the file, and the whitespace-normalized source line, plus an
occurrence count for identical lines. It does not use line numbers, so it survives
unrelated edits above the violation.
"""

import hashlib
import json
from collections.abc import Iterable
from typing import Final

from strictpy.model.diagnostics import Diagnostic

FORMAT_VERSION: Final = 1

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


def shrink(current: frozenset[str], existing: frozenset[str] | None) -> frozenset[str]:
    """The next baseline. A new baseline takes everything; an existing one only shrinks."""
    return current if existing is None else current & existing


def render(baseline: frozenset[str]) -> str:
    """The baseline file's contents."""
    document = {"version": FORMAT_VERSION, "fingerprints": sorted(baseline)}
    return json.dumps(document, indent=2) + "\n"


def _base(diagnostic: Diagnostic, line_text: str) -> str:
    key = f"{diagnostic.rule_id}|{diagnostic.span.path}|{' '.join(line_text.split())}"
    return hashlib.sha256(key.encode()).hexdigest()[:20]
