"""Names known to be pure without looking at their code. Core."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final, final

NEVER_PURE: Final = ("typing.BinaryIO.", "typing.IO.", "typing.TextIO.")
"""Under a pure pattern (`typing.*`), but streams: `file.write(...)` through a `TextIO`
annotation writes to a file."""


@final
@dataclass(frozen=True, slots=True)
class Allowlist:
    """Exact names, plus prefixes from `"module.*"` patterns."""

    exact: frozenset[str]
    prefixes: tuple[str, ...]

    def allows(self, fullname: str) -> bool:
        """True if `fullname` is listed or under a listed prefix, and not `NEVER_PURE`.

        A listed class also covers its own constructor: `builtins.zip` allows
        `builtins.zip.__init__`.
        """
        if fullname.startswith(NEVER_PURE):
            return False
        names = (fullname, *_constructed_class(fullname))
        return any(
            name in self.exact or any(name.startswith(p) for p in self.prefixes) for name in names
        )


def _constructed_class(fullname: str) -> tuple[str, ...]:
    for suffix in (".__init__", ".__new__"):
        if fullname.endswith(suffix):
            return (fullname.removesuffix(suffix),)
    return ()


def build_allowlist(patterns: Iterable[str]) -> Allowlist:
    """An allowlist from patterns like `"math.*"` and `"json.dumps"`."""
    listed = tuple(patterns)
    return Allowlist(
        exact=frozenset(p for p in listed if not p.endswith(".*")),
        prefixes=tuple(sorted({p.removesuffix("*") for p in listed if p.endswith(".*")})),
    )


EMPTY_ALLOWLIST: Final = build_allowlist(())
