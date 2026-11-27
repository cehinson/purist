"""Configuration model and zone assignment. Core: pure functions over frozen data."""

from dataclasses import dataclass
from enum import Enum
from typing import Final, final


class Zone(Enum):
    """Where a module sits in the core/shell design. The zone decides which rules apply."""

    CORE = "core"
    KERNEL = "kernel"
    SHELL = "shell"
    ROOT = "root"


ALL_ZONES: Final = frozenset(Zone)
PURE_ZONES: Final = frozenset({Zone.CORE, Zone.KERNEL})
NOT_ROOT: Final = frozenset({Zone.CORE, Zone.KERNEL, Zone.SHELL})


@final
@dataclass(frozen=True, slots=True)
class Config:
    """The `[tool.strictpy]` table, validated."""

    core: tuple[str, ...] = ()
    kernel: tuple[str, ...] = ()
    composition_root: str | None = None
    core_tests: tuple[str, ...] = ()
    source_roots: tuple[str, ...] = ("src", ".")
    exclude: tuple[str, ...] = ()
    baseline: str | None = None
    disable: frozenset[str] = frozenset()

    @property
    def first_party(self) -> frozenset[str]:
        """Top-level package names that belong to the project, taken from the zone prefixes."""
        prefixes = (*self.core, *self.kernel, *self.root_prefixes)
        return frozenset(prefix.split(".")[0] for prefix in prefixes)

    @property
    def root_prefixes(self) -> tuple[str, ...]:
        """The composition root as a prefix tuple (empty if not configured)."""
        return () if self.composition_root is None else (self.composition_root,)


@final
@dataclass(frozen=True, slots=True)
class ConfigError:
    """The configuration could not be read or is invalid."""

    message: str


type ConfigResult = Config | ConfigError


def is_within(module: str, prefix: str) -> bool:
    """True if `module` is `prefix` or a submodule of it."""
    return module == prefix or module.startswith(prefix + ".")


def zone_of(module: str, config: Config) -> Zone:
    """Zone of a module. The longest matching prefix wins; unlisted modules are shell."""
    candidates = (
        *((prefix, Zone.CORE) for prefix in config.core),
        *((prefix, Zone.KERNEL) for prefix in config.kernel),
        *((prefix, Zone.ROOT) for prefix in config.root_prefixes),
    )
    matching = tuple(
        (len(prefix), zone) for prefix, zone in candidates if is_within(module, prefix)
    )
    if not matching:
        return Zone.SHELL
    return max(matching, key=lambda match: match[0])[1]
