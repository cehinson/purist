"""Read the imports of installed libraries, for I/O inference. Shell.

Libraries are found by top-level name on the project's search path (the `sys.path` of its
interpreter, which may not be purist's), without importing anything, and their files are
parsed, never run.

Parsing a large library takes a while, so what was read is kept in a cache file in the
project (`.purist_cache/`). A library is read again when any of its files changes size
or modification time, which covers upgrades and editable installs.
"""

import ast
import hashlib
import importlib.machinery
import json
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Final

CACHE_DIRECTORY: Final = ".purist_cache"
CACHE_FILE: Final = "library-imports.json"
CACHE_FORMAT: Final = 1
"""Bumped when what is cached changes, so an old cache is ignored."""

type Modules = tuple[tuple[str, tuple[str, ...]], ...]
type Entry = tuple[str, Modules]
"""A library's files' fingerprint, and what each of its modules imports."""


def read_library_imports(
    tops: Iterable[str],
    first_party: frozenset[str],
    search_path: tuple[Path, ...],
    cache: Path | None = None,
) -> MappingProxyType[str, tuple[str, ...]]:
    """What each module of the given top-level libraries, found on `search_path`, imports
    by absolute name (`from a import b` gives `a.b`). The standard library and the project
    are skipped. With `cache`, the project directory, libraries read before and unchanged
    since are taken from its cache file."""
    skip = first_party | frozenset(sys.stdlib_module_names)
    known = {} if cache is None else _read_cache(cache)
    entries = {top: _entry(top, search_path, known.get(top)) for top in sorted(set(tops) - skip)}
    if cache is not None and any(known.get(top) != entry for top, entry in entries.items()):
        _write_cache(cache, {**known, **entries})
    return MappingProxyType(
        {name: imports for _, modules in entries.values() for name, imports in modules}
    )


def is_installed(top: str, search_path: tuple[Path, ...]) -> bool:
    """Whether the top-level module `top` is on `search_path`."""
    return _find(top, search_path) is not None


def _entry(top: str, search_path: tuple[Path, ...], cached: Entry | None) -> Entry:
    sources = _sources(top, search_path)
    key = _fingerprint(path for path, _ in sources)
    if cached is not None and cached[0] == key:
        return cached
    return key, tuple(m for path, roots in sources for m in _module(path, top, roots))


def _find(top: str, search_path: tuple[Path, ...]) -> importlib.machinery.ModuleSpec | None:
    """Where `top` would be imported from, on `search_path` rather than purist's own
    `sys.path`."""
    try:
        return importlib.machinery.PathFinder.find_spec(top, [str(p) for p in search_path])
    except (ImportError, ValueError):
        return None


def _sources(top: str, search_path: tuple[Path, ...]) -> tuple[tuple[Path, tuple[Path, ...]], ...]:
    """The library's source files, each with the package directories it may be under."""
    spec = _find(top, search_path)
    if spec is None:
        return ()
    roots = tuple(Path(p) for p in spec.submodule_search_locations or ())
    if roots:
        return tuple((f, roots) for root in roots for f in sorted(root.rglob("*.py")))
    origin = Path(spec.origin) if spec.origin else None
    if origin is None or origin.suffix != ".py":
        return ()  # compiled, or built in: nothing to read
    return ((origin, ()),)


def _fingerprint(paths: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        digest.update(f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def _module(path: Path, top: str, roots: tuple[Path, ...]) -> Modules:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return ()
    root = next((r for r in roots if path.is_relative_to(r)), None)
    parts = [top] if root is None else [top, *path.relative_to(root).with_suffix("").parts]
    if parts[-1] == "__init__":
        parts.pop()
    if not all(part.isidentifier() for part in parts):
        return ()  # a script or test data shipped inside the package
    return ((".".join(parts), _imports(tree)),)


def _imports(tree: ast.Module) -> tuple[str, ...]:
    found: list[str] = []
    for node in _runtime_nodes(tree):
        match node:
            case ast.Import(names=aliases):
                found.extend(alias.name for alias in aliases)
            case ast.ImportFrom(module=str(module), names=aliases, level=0):
                found.extend(f"{module}.{alias.name}" for alias in aliases)
            case _:
                pass  # relative imports stay inside the library
    return tuple(found)


def _runtime_nodes(tree: ast.Module) -> Iterable[ast.AST]:
    """Every node except those under `if TYPE_CHECKING:`, which never runs, breadth first
    like `ast.walk`."""
    found: list[ast.AST] = [tree]
    for node in found:  # `found` grows as it goes
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            found.extend(node.orelse)
        else:
            found.extend(ast.iter_child_nodes(node))
    return found


def _is_type_checking(test: ast.expr) -> bool:
    match test:
        case ast.Name(id="TYPE_CHECKING") | ast.Attribute(attr="TYPE_CHECKING"):
            return True
        case _:
            return False


def _read_cache(project: Path) -> dict[str, Entry]:
    """The cached libraries; nothing if the file is missing, unreadable, or old."""
    try:
        data = json.loads((project / CACHE_DIRECTORY / CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("format") != CACHE_FORMAT:
        return {}
    libraries = data.get("libraries")
    if not isinstance(libraries, dict):
        return {}
    return {
        top: entry for top, raw in libraries.items() if (entry := _parse_entry(raw)) is not None
    }


def _parse_entry(raw: object) -> Entry | None:
    match raw:
        case {"key": str(key), "modules": dict(modules)}:
            parsed = tuple(
                (name, tuple(imports))
                for name, imports in modules.items()
                if isinstance(imports, list) and all(isinstance(i, str) for i in imports)
            )
            return (key, parsed) if len(parsed) == len(modules) else None
        case _:
            return None


def _write_cache(project: Path, entries: Mapping[str, Entry]) -> None:
    """Write the cache, with a `.gitignore` so it is never committed. A cache that can't
    be written only costs time on the next run."""
    directory = project / CACHE_DIRECTORY
    document = {
        "format": CACHE_FORMAT,
        "libraries": {
            top: {"key": key, "modules": {name: list(imports) for name, imports in modules}}
            for top, (key, modules) in sorted(entries.items())
        },
    }
    try:
        directory.mkdir(exist_ok=True)
        (directory / ".gitignore").write_text("# Created by purist.\n*\n", encoding="utf-8")
        (directory / CACHE_FILE).write_text(json.dumps(document), encoding="utf-8")
    except OSError:
        return
