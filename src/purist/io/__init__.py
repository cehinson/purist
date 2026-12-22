"""Shell: files, git, and the project's Python environment."""

from purist.io.allowlist_file import allowlist_patterns, load_allowlist, with_library_defaults
from purist.io.baseline_file import (
    BaselineError,
    Hashed,
    Listed,
    read_baseline,
    read_recorded,
    write_baseline,
)
from purist.io.config_file import find_pyproject, load_config
from purist.io.environment import find_environment
from purist.io.files import (
    discover,
    load_sources,
    module_name,
    named_from_roots,
    relative_display,
    source_root_dirs,
    write_source,
)
from purist.io.git import GitError, changed_lines
from purist.io.packages import is_installed, read_library_imports
from purist.io.ruff_config import read_ruff_config

__all__ = [
    "BaselineError",
    "GitError",
    "Hashed",
    "Listed",
    "allowlist_patterns",
    "changed_lines",
    "discover",
    "find_environment",
    "find_pyproject",
    "is_installed",
    "load_allowlist",
    "load_config",
    "load_sources",
    "module_name",
    "named_from_roots",
    "read_baseline",
    "read_library_imports",
    "read_recorded",
    "read_ruff_config",
    "relative_display",
    "source_root_dirs",
    "with_library_defaults",
    "write_baseline",
    "write_source",
]
