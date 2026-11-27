"""Load and validate `[tool.strictpy]` from pyproject.toml.

Shell: reads files and parses untyped TOML into the frozen `Config`.
"""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from strictpy.config.model import Config, ConfigError, ConfigResult

_LIST_KEYS: Final = frozenset(
    {
        "core",
        "kernel",
        "composition_root",
        "core_tests",
        "tests",
        "immutable_types",
        "pure_functions",
        "source_roots",
        "exclude",
        "disable",
    }
)
_STRING_KEYS: Final = frozenset({"baseline"})
_KNOWN_KEYS: Final = _LIST_KEYS | _STRING_KEYS


def find_pyproject(start: Path) -> Path | None:
    """The nearest pyproject.toml in `start` or one of its parents."""
    for directory in (start, *start.parents):
        candidate = directory / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return None


def load_config(pyproject: Path) -> ConfigResult:
    """Read `[tool.strictpy]` from a pyproject.toml file."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return ConfigError(f"cannot read {pyproject}: {error}")
    tool = data.get("tool")
    section = tool.get("strictpy") if isinstance(tool, dict) else None
    if section is None:
        return Config()
    if not isinstance(section, dict):
        return ConfigError("[tool.strictpy] must be a table")
    return parse_config(section)


def parse_config(raw: Mapping[str, object]) -> ConfigResult:
    """Validate a raw `[tool.strictpy]` table."""
    unknown = sorted(set(raw) - _KNOWN_KEYS)
    if unknown:
        return ConfigError(f"unknown key(s) in [tool.strictpy]: {', '.join(unknown)}")
    core = _strings(raw, "core", ())
    if isinstance(core, ConfigError):
        return core
    kernel = _strings(raw, "kernel", ())
    if isinstance(kernel, ConfigError):
        return kernel
    core_tests = _strings(raw, "core_tests", ())
    if isinstance(core_tests, ConfigError):
        return core_tests
    tests = _strings(raw, "tests", ("tests",))
    if isinstance(tests, ConfigError):
        return tests
    immutable_types = _strings(raw, "immutable_types", ())
    if isinstance(immutable_types, ConfigError):
        return immutable_types
    pure_functions = _strings(raw, "pure_functions", ())
    if isinstance(pure_functions, ConfigError):
        return pure_functions
    source_roots = _strings(raw, "source_roots", ("src", "."))
    if isinstance(source_roots, ConfigError):
        return source_roots
    exclude = _strings(raw, "exclude", ())
    if isinstance(exclude, ConfigError):
        return exclude
    disable = _strings(raw, "disable", ())
    if isinstance(disable, ConfigError):
        return disable
    root = _strings(raw, "composition_root", ())
    if isinstance(root, ConfigError):
        return root
    baseline = _optional_string(raw, "baseline")
    if isinstance(baseline, ConfigError):
        return baseline
    return Config(
        core=core,
        kernel=kernel,
        composition_root=root,
        core_tests=core_tests,
        tests=tests,
        immutable_types=frozenset(immutable_types),
        pure_functions=pure_functions,
        source_roots=source_roots,
        exclude=exclude,
        baseline=baseline,
        disable=frozenset(disable),
    )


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


def _optional_string(raw: Mapping[str, object], key: str) -> str | ConfigError | None:
    value = raw.get(key)
    if value is None or isinstance(value, str):
        return value
    return ConfigError(f"`{key}` must be a string")
