"""Load the knowledge shipped with strictpy: pure stdlib functions and common libraries. Shell."""

import dataclasses
import tomllib
from importlib import resources

from strictpy.config.model import Config
from strictpy.semantic.allowlist import Allowlist, build_allowlist


def load_allowlist(project_patterns: tuple[str, ...]) -> Allowlist:
    """strictpy's stdlib allowlist plus the project's `pure_functions`."""
    shipped = _strings(_read("pure_stdlib.toml"), "pure")
    return build_allowlist((*shipped, *project_patterns))


def with_library_defaults(config: Config) -> Config:
    """`config` plus what strictpy ships about common libraries (FastAPI, SQLAlchemy, ...)."""
    data = _read("libraries.toml")
    return dataclasses.replace(
        config,
        pure_functions=(*_strings(data, "pure"), *config.pure_functions),
        immutable_types=config.immutable_types | frozenset(_strings(data, "immutable")),
        framework_globals=config.framework_globals | frozenset(_strings(data, "framework_globals")),
        not_resources=config.not_resources | frozenset(_strings(data, "not_resources")),
        resources=config.resources | frozenset(_strings(data, "resources")),
    )


def _read(name: str) -> dict[str, object]:
    return tomllib.loads(resources.files("strictpy.data").joinpath(name).read_text("utf-8"))


def _strings(data: dict[str, object], key: str) -> tuple[str, ...]:
    entries = data.get(key, [])
    return tuple(str(e) for e in entries if isinstance(e, str)) if isinstance(entries, list) else ()
