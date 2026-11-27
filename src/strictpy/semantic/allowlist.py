"""Names known to be pure without looking at their code. Core."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, final


@final
@dataclass(frozen=True, slots=True)
class Allowlist:
    """Exact names, plus prefixes from `"module.*"` patterns."""

    exact: frozenset[str]
    prefixes: tuple[str, ...]

    def allows(self, fullname: str) -> bool:
        """True if `fullname` is listed or falls under a listed prefix."""
        return fullname in self.exact or any(fullname.startswith(p) for p in self.prefixes)


def build_allowlist(patterns: Iterable[str]) -> Allowlist:
    """An allowlist from patterns like `"math.*"` and `"json.dumps"`."""
    listed = tuple(patterns)
    return Allowlist(
        exact=frozenset(p for p in listed if not p.endswith(".*")),
        prefixes=tuple(sorted({p.removesuffix("*") for p in listed if p.endswith(".*")})),
    )


EMPTY_ALLOWLIST: Final = build_allowlist(())
