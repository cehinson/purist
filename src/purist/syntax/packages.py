"""What each package's `__init__` offers the rest of the project. Core."""

import ast
from types import MappingProxyType

from purist.syntax.context import FileContext
from purist.syntax.index import PackageEntry


def package_entry(ctx: FileContext) -> PackageEntry | None:
    """The names a package's `__init__` imports and lists in `__all__`; None for a
    module that is not a package's `__init__`."""
    if not ctx.is_package:
        return None
    sources = {
        alias.asname or alias.name: module
        for node in ctx.tree.body
        if isinstance(node, ast.ImportFrom)
        if (module := ctx.resolve_import(node.module, node.level)) is not None
        for alias in node.names
        if alias.name != "*"
    }
    return PackageEntry(ctx.module, MappingProxyType(sources), listed_names(ctx.tree))


def listed_names(tree: ast.Module) -> frozenset[str] | None:
    """The names a literal `__all__` lists, or None if there is none."""
    for node in tree.body:
        match node:
            case (
                ast.Assign(
                    targets=[ast.Name(id="__all__")],
                    value=ast.List(elts=names) | ast.Tuple(elts=names),
                )
                | ast.AnnAssign(
                    target=ast.Name(id="__all__"),
                    value=ast.List(elts=names) | ast.Tuple(elts=names),
                )
            ):
                return frozenset(
                    name.value
                    for name in names
                    if isinstance(name, ast.Constant) and isinstance(name.value, str)
                )
            case _:
                pass
    return None
