"""Read the imports of installed libraries, for I/O inference. Shell.

Libraries are found with `importlib.util.find_spec` on top-level names only, which looks
on `sys.path` without importing anything, and their files are parsed, never run.
"""

import ast
import importlib.util
import sys
from collections.abc import Iterable
from pathlib import Path
from types import MappingProxyType


def read_library_imports(
    tops: Iterable[str], first_party: frozenset[str]
) -> MappingProxyType[str, tuple[str, ...]]:
    """What each module of the given top-level libraries imports by absolute name
    (`from a import b` gives `a.b`). The standard library and the project are skipped."""
    skip = first_party | frozenset(sys.stdlib_module_names)
    return MappingProxyType(
        {name: imports for top in sorted(set(tops) - skip) for name, imports in _modules(top)}
    )


def _modules(top: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    try:
        spec = importlib.util.find_spec(top)
    except (ImportError, ValueError):
        return ()
    if spec is None:
        return ()
    roots = tuple(Path(p) for p in spec.submodule_search_locations or ())
    if roots:
        files = (f for root in roots for f in sorted(root.rglob("*.py")))
        return tuple(m for f in files for m in _module(f, top, roots))
    origin = Path(spec.origin) if spec.origin else None
    if origin is None or origin.suffix != ".py":
        return ()  # compiled, or built in: nothing to read
    return _module(origin, top, ())


def _module(
    path: Path, top: str, roots: tuple[Path, ...]
) -> tuple[tuple[str, tuple[str, ...]], ...]:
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
