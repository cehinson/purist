"""Attribute names that must stay writable, so no fix may make them `Final`. Core.

Names only, not which object has them: a name assigned on anything is left alone.
"""

import ast
from collections.abc import Iterator

from purist.syntax.context import FileContext


def written_names(ctx: FileContext) -> frozenset[str]:
    """Attributes the file assigns or deletes on any object (`config.debug = True`), and
    those its protocols declare: a class with a `Final` one doesn't match the protocol."""
    return frozenset(name for node in ast.walk(ctx.tree) for name in _written(node, ctx))


def overriding_names(ctx: FileContext) -> frozenset[str]:
    """Attributes the file's subclasses set in their bodies: a base can't make them `Final`."""
    return frozenset(
        name
        for node in ast.walk(ctx.tree)
        if isinstance(node, ast.ClassDef) and node.bases
        for name in _declared(node)
    )


def _written(node: ast.AST, ctx: FileContext) -> Iterator[str]:
    match node:
        case ast.Attribute(attr=attr, ctx=ast.Store() | ast.Del()):
            yield attr
        case ast.Call(
            func=ast.Name(id="setattr" | "delattr"), args=[_, ast.Constant(value=str(attr)), *_]
        ):
            yield attr
        case ast.ClassDef(bases=bases) if any(_is_protocol(base, ctx) for base in bases):
            yield from _declared(node)
        case _:
            pass


def _is_protocol(base: ast.expr, ctx: FileContext) -> bool:
    target = base.value if isinstance(base, ast.Subscript) else base
    return ctx.is_typing_name(target, "Protocol")


def _declared(node: ast.ClassDef) -> Iterator[str]:
    for stmt in node.body:
        match stmt:
            case ast.AnnAssign(target=ast.Name(id=name)):
                yield name
            case ast.Assign(targets=targets):
                yield from (target.id for target in targets if isinstance(target, ast.Name))
            case _:
                pass
