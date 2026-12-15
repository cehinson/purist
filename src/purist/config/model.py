"""Configuration model and zone assignment. Core: pure functions over frozen data."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, final

REMOVED_RULES: Final = MappingProxyType(
    {
        "MYPY": "removed: purist no longer reports mypy's own type errors; run mypy for "
        "those, and delete this entry",
    }
)
"""Rule IDs purist once had, and what to do about them in a config."""


class Zone(Enum):
    """Where a module sits in the core/shell design. The zone decides which rules apply."""

    CORE = "core"
    KERNEL = "kernel"
    SHELL = "shell"
    ROOT = "root"


class ProjectKind(Enum):
    """What the project is. A preset: it sets the defaults of other settings."""

    APPLICATION = "application"
    """Has a composition root that builds the services."""
    LIBRARY = "library"
    """Its users' code is the composition root: building its own objects is its job, and
    it checks its arguments the Python way. DI001 runs only in core and kernel, and
    `raise_policy` defaults to `preconditions`."""


class RaisePolicy(Enum):
    """What core and kernel may raise (ERR002), besides programmer errors."""

    VALUES = "values"
    """Nothing else: every failure a caller can meet is in the return type."""
    PRECONDITIONS = "preconditions"
    """Also built-in `ValueError` and `TypeError`, for arguments a function doesn't accept.
    Custom exception classes are still domain failures."""


ALL_ZONES: Final = frozenset(Zone)
PURE_ZONES: Final = frozenset({Zone.CORE, Zone.KERNEL})
NOT_ROOT: Final = frozenset({Zone.CORE, Zone.KERNEL, Zone.SHELL})


@final
@dataclass(frozen=True, slots=True)
class Config:
    """The `[tool.purist]` table, validated."""

    core: tuple[str, ...] = ()
    kernel: tuple[str, ...] = ()
    composition_root: tuple[str, ...] = ()
    """Entry-point modules: the wiring module, plus e.g. `__main__`."""
    core_tests: tuple[str, ...] = ()
    tests: tuple[str, ...] = ("tests",)
    """Test directories, besides those found by convention (`is_test_path`). Rules about
    production design skip test files (`RuleMeta.in_tests`)."""
    immutable_types: frozenset[str] = frozenset()
    """Third-party classes to treat as deeply immutable, by full name."""
    pure_functions: tuple[str, ...] = ()
    """Extra functions known to be pure: full names or `prefix.*` patterns."""
    framework_globals: frozenset[str] = frozenset()
    """Mutable framework classes the shell may keep at module level (routers, tables)."""
    not_resources: frozenset[str] = frozenset()
    """Context managers with `close()` that need no `with` (RES001), e.g. HTTP responses."""
    resources: frozenset[str] = frozenset()
    """Subclasses of `not_resources` that do need `with`, e.g. server-side cursors."""
    source_roots: tuple[str, ...] = ("src", ".")
    exclude: tuple[str, ...] = ()
    baseline: str | None = None
    suppression_budget: int = 0
    """Suppressions a change may add before `--diff` reports SUP004."""
    disable: frozenset[str] = frozenset()
    enable: frozenset[str] = frozenset()
    """Opt-in rules to run (`RuleMeta.opt_in`)."""
    kind: ProjectKind = ProjectKind.APPLICATION
    raise_policy: RaisePolicy = RaisePolicy.VALUES
    """Resolved when loading: absent, it follows `kind`."""
    io_modules: frozenset[str] = frozenset()
    """Third-party modules that exist for I/O, beyond the built-in list (`EFFECT_MODULES`):
    core may not import them (LAY003), and calling into them makes a class a service."""
    allowed_raises: frozenset[str] = frozenset()
    """Exceptions core and kernel may raise under any policy, by full name
    (`builtins.LookupError`, `mylib.errors.InvalidArgument`)."""

    @property
    def first_party(self) -> frozenset[str]:
        """Top-level package names that belong to the project, taken from the zone prefixes."""
        prefixes = (*self.core, *self.kernel, *self.composition_root)
        return frozenset(prefix.split(".")[0] for prefix in prefixes)


@final
@dataclass(frozen=True, slots=True)
class ConfigError:
    """The configuration could not be read or is invalid."""

    message: str


type ConfigResult = Config | ConfigError


TEST_DIRECTORIES: Final = frozenset({"tests", "test"})


def is_test_path(path: str, tests: tuple[str, ...]) -> bool:
    """True for a test file, by its project-relative POSIX path: under one of the `tests`
    directories, under any directory named `tests` or `test`, or named the way pytest
    finds tests (`test_*.py`, `*_test.py`, `*_tests.py`, `conftest.py`)."""
    *directories, name = path.split("/")
    return (
        any(path == t.rstrip("/") or path.startswith(t.rstrip("/") + "/") for t in tests)
        or any(directory in TEST_DIRECTORIES for directory in directories)
        or name == "conftest.py"
        or name.startswith("test_")
        or name.endswith(("_test.py", "_tests.py"))
    )


def is_within(module: str, prefix: str) -> bool:
    """True if `module` is `prefix` or a submodule of it."""
    return module == prefix or module.startswith(prefix + ".")


def unmatched_zones(config: Config, modules: Iterable[str]) -> tuple[tuple[str, str], ...]:
    """Each zone entry that names none of `modules`, with its setting: `("core",
    "app.domian")`. A typo there leaves the module in the shell, and nothing says so."""
    names = frozenset(modules)
    settings = (
        ("core", config.core),
        ("kernel", config.kernel),
        ("composition_root", config.composition_root),
    )
    return tuple(
        (setting, entry)
        for setting, entries in settings
        for entry in entries
        if not any(is_within(module, entry) for module in names)
    )


def unknown_rules(config: Config, known: frozenset[str]) -> ConfigError | None:
    """An error naming the rule IDs in `disable` and `enable` that aren't rules."""
    unknown = sorted((config.disable | config.enable) - known)
    if not unknown:
        return None
    named = ", ".join(_unknown_rule(rule, known) for rule in unknown)
    return ConfigError(
        f"unknown rule(s) in `disable` or `enable`: {named}. `purist rules` lists them."
    )


def _unknown_rule(rule: str, known: frozenset[str]) -> str:
    if rule.upper() in known:
        return f"{rule} (write {rule.upper()})"
    removed = REMOVED_RULES.get(rule.upper())
    return rule if removed is None else f"{rule} ({removed})"


def zone_of(module: str, config: Config) -> Zone:
    """Zone of a module. The longest matching prefix wins; unlisted modules are shell."""
    candidates = (
        *((prefix, Zone.CORE) for prefix in config.core),
        *((prefix, Zone.KERNEL) for prefix in config.kernel),
        *((prefix, Zone.ROOT) for prefix in config.composition_root),
    )
    matching = tuple(
        (len(prefix), zone) for prefix, zone in candidates if is_within(module, prefix)
    )
    if not matching:
        return Zone.SHELL
    return max(matching, key=lambda match: match[0])[1]
