"""Load the knowledge shipped with strictpy: pure stdlib functions and common libraries. Shell."""

import dataclasses
import tomllib
from collections.abc import Mapping
from importlib import resources
from types import MappingProxyType

from strictpy.config.model import Config
from strictpy.semantic.allowlist import Allowlist, build_allowlist


def allowlist_patterns(project_patterns: tuple[str, ...]) -> tuple[str, ...]:
    """strictpy's stdlib allowlist plus the project's `pure_functions`, as written."""
    return (*_strings(_read("pure_stdlib.toml"), "pure"), *project_patterns)


def load_allowlist(
    project_patterns: tuple[str, ...], canonical: Mapping[str, str] = MappingProxyType({})
) -> Allowlist:
    """The allowlist for `project_patterns`, plus each pattern's `canonical` form: where
    the type backend found the name defined (`socket.htons` is `_socket.htons`)."""
    patterns = allowlist_patterns(project_patterns)
    return build_allowlist((*patterns, *(canonical[p] for p in patterns if p in canonical)))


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
