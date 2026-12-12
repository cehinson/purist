"""The names each file uses from other modules of the project. Core."""

import ast
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from purist.syntax.context import FileContext

type Use = tuple[str, str]
"""A module and a name it defines that another module uses."""

EVERYTHING: Final = "*"
"""The name a star import uses: all of the module's names."""
DOTTED: Final = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+(?::[A-Za-z_]\w*)?")
"""A string naming an object, as entry points and settings do: `pkg.mod.name` or
`pkg.mod:name`."""


def outside_uses(ctx: FileContext) -> frozenset[Use]:
    """What this file uses of other modules: names it imports from them, modules it
    imports, attributes it reads of modules it imports, and objects strings name, as
    `"app.views:index"`. A module passed around as a value may have any of its names
    read, as `module.register(...)` in a loop over modules: it is used whole."""
    aliases = _module_aliases(ctx)
    uses = {
        *_imported_names(ctx),
        *_imported_modules(ctx),
        *(use for node in ast.walk(ctx.tree) if (use := _attribute_use(node, aliases))),
        *(use for node in ast.walk(ctx.tree) if (use := _string_use(node))),
        *_whole_uses(ctx, aliases),
    }
    return frozenset(use for use in uses if use[0] != ctx.module)


def _imported_names(ctx: FileContext) -> tuple[Use, ...]:
    return tuple(
        (module, alias.name)
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.ImportFrom)
        if (module := ctx.resolve_import(node.module, node.level)) is not None
        for alias in node.names
    )


def _imported_modules(ctx: FileContext) -> tuple[Use, ...]:
    """`(a, b)` and `(a.b, c)` for `import a.b.c`: each module a package offers."""
    return tuple(
        (".".join(parts[:depth]), parts[depth])
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        for parts in (alias.name.split("."),)
        for depth in range(1, len(parts))
    )


def _whole_uses(ctx: FileContext, aliases: Mapping[str, str]) -> tuple[Use, ...]:
    """`(module, EVERYTHING)` for each imported name read other than for an attribute.
    Most are functions or classes, for which this use is never looked up."""
    read_from = {id(node.value) for node in ast.walk(ctx.tree) if isinstance(node, ast.Attribute)}
    return tuple(
        (aliases[node.id], EVERYTHING)
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        if node.id in aliases and id(node) not in read_from
    )


def _module_aliases(ctx: FileContext) -> MappingProxyType[str, str]:
    """Each local name an import binds to what may be a module: `np` to `numpy`, `os` to
    `os` for `import os.path`, `mod` to `pkg.mod` for `from pkg import mod`."""
    return MappingProxyType(
        dict(pair for node in ast.walk(ctx.tree) for pair in _bound_modules(node, ctx))
    )


def _bound_modules(node: ast.AST, ctx: FileContext) -> tuple[tuple[str, str], ...]:
    match node:
        case ast.Import(names=names):
            return tuple(
                (alias.asname, alias.name) if alias.asname else (alias.name.split(".")[0],) * 2
                for alias in names
            )
        case ast.ImportFrom(module=module, level=level, names=names):
            base = ctx.resolve_import(module, level)
            if base is None:
                return ()
            return tuple((alias.asname or alias.name, f"{base}.{alias.name}") for alias in names)
        case _:
            return ()


def _attribute_use(node: ast.AST, aliases: Mapping[str, str]) -> Use | None:
    """`(pkg.mod, name)` for `mod.name` when `mod` is bound to `pkg.mod`; a longer chain
    is its own attribute node, so each step of it is a use."""
    if not isinstance(node, ast.Attribute):
        return None
    parts: list[str] = []
    value: ast.expr = node.value
    while isinstance(value, ast.Attribute):
        parts.append(value.attr)
        value = value.value
    if not isinstance(value, ast.Name) or value.id not in aliases:
        return None
    module = ".".join((aliases[value.id], *reversed(parts)))
    return (module, node.attr)


def _string_use(node: ast.AST) -> Use | None:
    match node:
        case ast.Constant(value=str(text)) if DOTTED.fullmatch(text):
            module, _, name = text.rpartition(":") if ":" in text else text.rpartition(".")
            return (module, name)
        case _:
            return None
