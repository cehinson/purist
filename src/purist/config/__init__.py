"""Configuration: the validated `[tool.purist]` table and zone assignment. Core;
`purist.io` reads it from pyproject.toml."""

from purist.config.model import (
    ALL_ZONES,
    NOT_ROOT,
    PURE_ZONES,
    Config,
    ConfigError,
    ConfigResult,
    ProjectKind,
    RaisePolicy,
    Zone,
    is_test_path,
    is_within,
    unknown_rules,
    unmatched_zones,
    zone_of,
)

__all__ = [
    "ALL_ZONES",
    "NOT_ROOT",
    "PURE_ZONES",
    "Config",
    "ConfigError",
    "ConfigResult",
    "ProjectKind",
    "RaisePolicy",
    "Zone",
    "is_test_path",
    "is_within",
    "unknown_rules",
    "unmatched_zones",
    "zone_of",
]
