"""API: module boundaries. Code outside a package goes through what the package offers,
code inside it does not, and no module reaches for another's private names. Core."""

import ast
from collections.abc import Iterable, Mapping, Sequence
from itertools import takewhile
from typing import Final

from purist.config import ALL_ZONES
from purist.model import Autofix, Diagnostic, Edit, Level, RuleMeta
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on
from purist.syntax.index import PackageEntry

API001: Final = RuleMeta(
    id="API001",
    title="Outside a package, import from the package",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a package that lists a name in `__all__` offers it from the package, so it can "
    "move the name between its modules without breaking the code that uses it.",
    fix="import the name from the package.",
)
API002: Final = RuleMeta(
    id="API002",
    title="Inside a package, import siblings by module",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="importing from your own package's `__init__` loads every module it imports, "
    "which may be this one: an import cycle that breaks when the order changes.",
    fix="import the name from the module that defines it.",
)
API003: Final = RuleMeta(
    id="API003",
    title="Don't import another module's private names",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a leading underscore means private to the module, or to the package for a "
    "module's name. Code elsewhere that uses it breaks when the module changes.",
    fix="make the name public if other modules need it, or use what is public.",
)

type ImportNode = ast.Import | ast.ImportFrom


def _check_package_import(node: ast.ImportFrom, ctx: FileContext) -> Diagnostics:
    """API001: `from pkg.module import name` outside `pkg`, which exports `name`."""
    module = ctx.resolve_import(node.module, node.level)
    if module is None:
        return ()
    names = tuple(alias.name for alias in node.names)
    offered = {
        name: package for name in names if (package := _exporter(module, name, ctx)) is not None
    }
    if not offered:
        return ()
    packages = sorted(set(offered.values()))
    listed = ", ".join(f"`{name}`" for name in offered)
    what = f"imports {listed} from `{module}`, which `{packages[0]}` exports"
    fix = f"import {listed} from `{packages[0]}`."
    whole = len(offered) == len(names) and len(packages) == 1
    autofix = _rewritten(node, ctx, {packages[0]: node.names}) if whole else None
    return (ctx.diagnostic(API001, node, what, fix=fix, autofix=autofix),)


def _exporter(module: str, name: str, ctx: FileContext) -> str | None:
    """The outermost package around `module`, but not around this file, whose `__all__`
    lists `name` as the one it imports from `module` or a package on the way to it."""
    for package in _enclosing_packages(module):
        if _is_inside(ctx.module, package):
            continue
        entry = ctx.index.packages.get(package)
        if entry is not None and _offers(entry, name, module):
            return package
    return None


def _offers(entry: PackageEntry, name: str, module: str) -> bool:
    source = entry.sources.get(name)
    # A source that is the package itself names its own submodule, as `utils` in
    # `from pkg import utils`, not a name of `module`.
    return (
        entry.exports is not None
        and name in entry.exports
        and source is not None
        and source != entry.name
        and (source == module or _is_inside(module, source))
    )


def _check_own_package(node: ast.ImportFrom, ctx: FileContext) -> Diagnostics:
    """API002: `from pkg import name` inside `pkg`, where `pkg` imports `name` from one of
    its modules."""
    package = ctx.resolve_import(node.module, node.level)
    if package is None or not _is_inside(ctx.module, package) or ctx.module == package:
        return ()
    entry = ctx.index.packages.get(package)
    if entry is None:
        return ()
    # Each name from where API001 would have it: the module the `__init__` imports it
    # from, or a package around that module, but not around this file, that offers it.
    sources = {
        alias.name: _exporter(source, alias.name, ctx) or source
        for alias in node.names
        if (source := entry.sources.get(alias.name)) is not None
        # The package's own modules, which its `__init__` imports from the package, and
        # the importing module itself are not names to import from elsewhere.
        and source not in {package, ctx.module}
    }
    if not sources:
        return ()
    listed = ", ".join(f"`{name}`" for name in sources)
    modules = ", ".join(f"`{module}`" for module in sorted(set(sources.values())))
    what = f"imports {listed} from its own package `{package}`"
    fix = f"import {listed} from {modules}."
    groups: dict[str, list[ast.alias]] = {}
    for alias in node.names:
        groups.setdefault(sources.get(alias.name, package), []).append(alias)
    autofix = _rewritten(node, ctx, groups)
    return (ctx.diagnostic(API002, node, what, fix=fix, autofix=autofix),)


def _check_private_import(node: ImportNode, ctx: FileContext) -> Diagnostics:
    """API003: a private name, or a name from a private module, of another module."""
    if _type_checking_only(node, ctx):
        return ()
    found: list[Diagnostic] = []
    for module, names in _imported(node, ctx):
        if not _is_project_module(module, ctx):
            continue
        hidden = _private_package(module)
        if hidden is not None and not _is_inside(ctx.module, hidden):
            what = f"imports from `{module}`, a module private to `{hidden}`"
            found.append(ctx.diagnostic(API003, node, what))
            continue
        private = [name for name in names if _is_private(name)]
        if private:
            listed = ", ".join(f"`{name}`" for name in private)
            what = f"imports {listed}, private to `{module}`"
            found.append(ctx.diagnostic(API003, node, what))
    return tuple(found)


def _imported(node: ImportNode, ctx: FileContext) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Each module an import reads, with the names it takes from it."""
    match node:
        case ast.ImportFrom(module=module, level=level, names=aliases):
            resolved = ctx.resolve_import(module, level)
            if resolved is None:
                return ()
            return ((resolved, tuple(alias.name for alias in aliases)),)
        case ast.Import(names=aliases):
            return tuple((alias.name, ()) for alias in aliases)


def _private_package(module: str) -> str | None:
    """The package a module is private to: `pkg` for `pkg._impl` and `pkg._impl.models`."""
    parts = module.split(".")
    for depth, part in enumerate(parts):
        if _is_private(part):
            return ".".join(parts[:depth]) or None
    return None


def _is_private(name: str) -> bool:
    """A name its module chose to hide: `_name`, but not `_` or a dunder."""
    return name.startswith("_") and name != "_" and not name.startswith("__")


def _is_project_module(module: str, ctx: FileContext) -> bool:
    top = module.split(".", maxsplit=1)[0]
    return top in ctx.config.first_party or top == ctx.module.split(".", maxsplit=1)[0]


def _type_checking_only(node: ast.AST, ctx: FileContext) -> bool:
    """Under `if TYPE_CHECKING:`, which only the type checker reads."""
    return any(
        isinstance(ancestor, ast.If) and _names_type_checking(ancestor.test)
        for ancestor in ctx.ancestors(node)
    )


def _names_type_checking(test: ast.expr) -> bool:
    match test:
        case ast.Name(id="TYPE_CHECKING") | ast.Attribute(attr="TYPE_CHECKING"):
            return True
        case _:
            return False


def _enclosing_packages(module: str) -> tuple[str, ...]:
    """The packages a module is inside, outermost first: `a`, `a.b` for `a.b.c`."""
    parts = module.split(".")
    return tuple(".".join(parts[:depth]) for depth in range(1, len(parts)))


def _is_inside(module: str, package: str) -> bool:
    return module == package or module.startswith(package + ".")


def _rewritten(
    node: ast.ImportFrom, ctx: FileContext, groups: Mapping[str, Sequence[ast.alias]]
) -> Autofix:
    """`node` replaced by one import per module in `groups`, written relative if `node`
    is, and indented as it is."""
    lines = [
        f"from {_written(module, node, ctx)} import {_aliases(aliases)}"
        for module, aliases in groups.items()
    ]
    text = ("\n" + " " * node.col_offset).join(lines)
    return Autofix((Edit(ctx.span(node), text),))


def _written(module: str, node: ast.ImportFrom, ctx: FileContext) -> str:
    """`module` as `node` would name it: absolute, or with dots if `node` uses them."""
    if node.level == 0:
        return module
    here = ctx.module.split(".") if ctx.is_package else ctx.module.split(".")[:-1]
    there = module.split(".")
    shared = sum(
        1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(here, there, strict=False))
    )
    # One dot is this package; each more goes up one.
    return "." * (len(here) - shared + 1) + ".".join(there[shared:])


def _aliases(aliases: Iterable[ast.alias]) -> str:
    return ", ".join(
        alias.name if alias.asname is None else f"{alias.name} as {alias.asname}"
        for alias in aliases
    )


RULES: Final = (
    on(API001, ast.ImportFrom, _check_package_import),
    on(API002, ast.ImportFrom, _check_own_package),
    on(API003, ast.Import, _check_private_import),
    on(API003, ast.ImportFrom, _check_private_import),
)
