"""Read which rules a project's ruff configuration selects, to tell it about the checks
purist leaves to ruff.

Shell: reads TOML files.
"""

import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from purist.config import NoRuffConfig, RuffConfig, RuffSelection, UnreadRuffConfig

RUFF_FILES: Final = (".ruff.toml", "ruff.toml")
"""ruff's own files, in the order ruff prefers them over `[tool.ruff]` in pyproject.toml."""


def read_ruff_config(root: Path) -> RuffConfig:
    """The ruff configuration in `root`, the file ruff would pick there."""
    for name in RUFF_FILES:
        path = root / name
        if path.is_file():
            table = _load(path)
            return UnreadRuffConfig() if table is None else _selection(table)
    pyproject = _load(root / "pyproject.toml") if (root / "pyproject.toml").is_file() else None
    tool = None if pyproject is None else pyproject.get("tool")
    ruff = tool.get("ruff") if isinstance(tool, dict) else None
    return _selection(ruff) if isinstance(ruff, dict) else NoRuffConfig()


def _load(path: Path) -> Mapping[str, object] | None:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None  # ruff reports its own broken configuration


def _selection(table: Mapping[str, object]) -> RuffConfig:
    """The selectors of a ruff table, its `lint` table winning over the older top-level
    keys. One that extends another file isn't followed."""
    if "extend" in table:
        return UnreadRuffConfig()
    nested = table.get("lint")
    lint: Mapping[str, object] = nested if isinstance(nested, dict) else {}
    select = _strings(lint, "select")
    if select is None:
        select = _strings(table, "select")
    chosen = RuffSelection().select if select is None else select
    extend = (*_all(table, "extend-select"), *_all(lint, "extend-select"))
    ignore = (
        *(item for key in ("ignore", "extend-ignore") for item in _all(table, key)),
        *(item for key in ("ignore", "extend-ignore") for item in _all(lint, key)),
    )
    return RuffSelection(select=(*chosen, *extend), ignore=ignore)


def _strings(table: Mapping[str, object], key: str) -> tuple[str, ...] | None:
    """A list of strings under `key`, or None if it isn't there (or isn't one)."""
    value = table.get(key)
    if not isinstance(value, list):
        return None
    return tuple(item for item in value if isinstance(item, str))


def _all(table: Mapping[str, object], key: str) -> tuple[str, ...]:
    return _strings(table, key) or ()
