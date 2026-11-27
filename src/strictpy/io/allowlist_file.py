"""Load the pure-function allowlist shipped with strictpy. Shell."""

import tomllib
from importlib import resources

from strictpy.semantic.allowlist import Allowlist, build_allowlist


def load_allowlist(project_patterns: tuple[str, ...]) -> Allowlist:
    """strictpy's stdlib allowlist plus the project's `pure_functions`."""
    text = resources.files("strictpy.data").joinpath("pure_stdlib.toml").read_text("utf-8")
    shipped = tomllib.loads(text).get("pure", [])
    patterns = tuple(str(entry) for entry in shipped if isinstance(entry, str))
    return build_allowlist((*patterns, *project_patterns))
