"""Load and validate `[tool.purist]` from pyproject.toml.

Shell: reads files and parses untyped TOML into the frozen `Config`.
"""

import tomllib
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Final

from purist.config.model import Config, ConfigError, ConfigResult, ProjectKind, RaisePolicy

_LIST_KEYS: Final = frozenset(
    {
        "core",
        "kernel",
        "composition_root",
        "core_tests",
        "tests",
        "immutable_types",
        "pure_functions",
        "framework_globals",
        "not_resources",
        "resources",
        "source_roots",
        "exclude",
        "disable",
        "enable",
        "allowed_raises",
        "io_modules",
    }
)
_STRING_KEYS: Final = frozenset({"baseline"})
_INTEGER_KEYS: Final = frozenset({"suppression_budget"})
_CHOICE_KEYS: Final = frozenset({"kind", "raise_policy"})
KNOWN_KEYS: Final = _LIST_KEYS | _STRING_KEYS | _INTEGER_KEYS | _CHOICE_KEYS


def find_pyproject(start: Path) -> Path | None:
    """The nearest pyproject.toml in `start` or one of its parents."""
    for directory in (start, *start.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def load_config(pyproject: Path) -> ConfigResult:
    """Read `[tool.purist]` from a pyproject.toml file."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return ConfigError(f"cannot read {pyproject}: {error}")
    tool = data.get("tool")
    section = tool.get("purist") if isinstance(tool, dict) else None
    if section is None:
        return Config()
    if not isinstance(section, dict):
        return ConfigError("[tool.purist] must be a table")
    return parse_config(section)


def parse_config(raw: Mapping[str, object]) -> ConfigResult:
    """Validate a raw `[tool.purist]` table."""
    unknown = sorted(set(raw) - KNOWN_KEYS)
    if unknown:
        return ConfigError(f"unknown key(s) in [tool.purist]: {', '.join(unknown)}")
    lists = _list_values(raw)
    if isinstance(lists, ConfigError):
        return lists
    baseline = _optional_string(raw, "baseline")
    if isinstance(baseline, ConfigError):
        return baseline
    budget = _count(raw, "suppression_budget")
    if isinstance(budget, ConfigError):
        return budget
    match _kind_and_policy(raw):
        case ConfigError() as error:
            return error
        case (kind, policy):
            return Config(
                core=lists["core"],
                kernel=lists["kernel"],
                composition_root=lists["composition_root"],
                core_tests=lists["core_tests"],
                tests=lists["tests"],
                immutable_types=frozenset(lists["immutable_types"]),
                pure_functions=lists["pure_functions"],
                framework_globals=frozenset(lists["framework_globals"]),
                not_resources=frozenset(lists["not_resources"]),
                resources=frozenset(lists["resources"]),
                source_roots=lists["source_roots"],
                exclude=lists["exclude"],
                baseline=baseline,
                suppression_budget=budget,
                disable=frozenset(lists["disable"]),
                enable=frozenset(lists["enable"]),
                kind=kind,
                raise_policy=policy,
                io_modules=frozenset(lists["io_modules"]),
                allowed_raises=frozenset(
                    name if "." in name else f"builtins.{name}" for name in lists["allowed_raises"]
                ),
            )


def _kind_and_policy(raw: Mapping[str, object]) -> tuple[ProjectKind, RaisePolicy] | ConfigError:
    """`kind`, and `raise_policy`, which defaults to what the kind needs."""
    match _choice(raw, "kind", ProjectKind, ProjectKind.APPLICATION):
        case ConfigError() as error:
            return error
        case ProjectKind() as kind:
            return _with_policy(raw, kind)


def _with_policy(
    raw: Mapping[str, object], kind: ProjectKind
) -> tuple[ProjectKind, RaisePolicy] | ConfigError:
    preset = RaisePolicy.PRECONDITIONS if kind is ProjectKind.LIBRARY else RaisePolicy.VALUES
    match _choice(raw, "raise_policy", RaisePolicy, preset):
        case ConfigError() as error:
            return error
        case RaisePolicy() as policy:
            return kind, policy


def _choice[E: Enum](
    raw: Mapping[str, object], key: str, choices: type[E], default: E
) -> E | ConfigError:
    """One of an enum's values, given by its string; `default` when absent."""
    value = raw.get(key)
    if value is None:
        return default
    for choice in choices:
        if choice.value == value:
            return choice
    shown = " or ".join(f'"{choice.value}"' for choice in choices)
    return ConfigError(f"`{key}` must be {shown}")


_LIST_DEFAULTS: Final = MappingProxyType({"tests": ("tests",), "source_roots": ("src", ".")})


def _list_values(raw: Mapping[str, object]) -> dict[str, tuple[str, ...]] | ConfigError:
    """Every list-valued key, with its default when absent."""
    values: dict[str, tuple[str, ...]] = {}
    for key in sorted(_LIST_KEYS):
        value = _strings(raw, key, _LIST_DEFAULTS.get(key, ()))
        if isinstance(value, ConfigError):
            return value
        values[key] = value
    return values


def _strings(
    raw: Mapping[str, object], key: str, default: tuple[str, ...]
) -> tuple[str, ...] | ConfigError:
    value = raw.get(key)
    if value is None:
        return default
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        items = tuple(item for item in value if isinstance(item, str))
        if len(items) == len(value):
            return items
    return ConfigError(f"`{key}` must be a string or a list of strings")


def _count(raw: Mapping[str, object], key: str) -> int | ConfigError:
    value = raw.get(key, 0)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return ConfigError(f"`{key}` must be a whole number, 0 or more")


def _optional_string(raw: Mapping[str, object], key: str) -> str | ConfigError | None:
    value = raw.get(key)
    if value is None or isinstance(value, str):
        return value
    return ConfigError(f"`{key}` must be a string")
