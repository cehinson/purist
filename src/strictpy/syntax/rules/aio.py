"""AIO: async code doesn't block the event loop. Shell."""

import ast
from typing import Final

from strictpy.config.model import Zone
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import NamedT, TypeRef
from strictpy.semantic.purity import PurityTable, is_blocking_call
from strictpy.semantic.view import SemanticView
from strictpy.syntax.callgraph import call_site, local_names
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import BLOCKING_CALLS
from strictpy.syntax.engine import Diagnostics, on_graph

AWAITABLE: Final = frozenset(
    {
        "typing.Awaitable",
        "typing.Coroutine",
        "collections.abc.Awaitable",
        "collections.abc.Coroutine",
        "asyncio.futures.Future",
        "asyncio.tasks.Task",
    }
)
ASYNC_PROTOCOL: Final = frozenset({"__await__", "__aenter__", "__aiter__"})

AIO001: Final = RuleMeta(
    id="AIO001",
    title="Async functions don't wait on blocking I/O",
    in_tests=False,
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.GRAPH,
    why="a blocking call inside `async def` stops the whole event loop until it returns: "
    "every other request waits.",
    fix="use the library's async API, or run it on a thread: "
    "`await asyncio.to_thread(func, *args)`.",
)


def _is_awaitable(t: TypeRef | None, view: SemanticView) -> bool:
    """A coroutine, task, or async context manager: made for the event loop."""
    if not isinstance(t, NamedT):
        return False
    facts = view.class_facts(t.fullname)
    ancestors = (t.fullname,) if facts is None else facts.ancestors
    methods = frozenset() if facts is None else facts.methods
    return any(a in AWAITABLE for a in ancestors) or bool(methods & ASYNC_PROTOCOL)


def _blocking_reason(
    call: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> str | None:
    name = ctx.qualified_name(call.func)
    if name in BLOCKING_CALLS:
        return f"calls `{name.removeprefix('builtins.')}()`"
    function = ctx.enclosing_function(call)
    site = call_site(call, frozenset() if function is None else local_names(function), ctx, view)
    if site is None or site.callee is None:
        return None
    path = purity.blocking.get(site.callee)
    if path is not None:
        return path.shown()
    library = site.callee.split(".", maxsplit=1)[0] not in purity.first_party
    if library and is_blocking_call(site.callee) and not _is_awaitable(view.type_of(call), view):
        return f"calls `{site.callee}`"
    return None


def _check_blocking(
    node: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    if not isinstance(ctx.enclosing_scope(node), ast.AsyncFunctionDef):
        return ()
    reason = _blocking_reason(node, ctx, view, purity)
    if reason is None:
        return ()
    what = f"`{ast.unparse(node.func)}(...)` blocks the event loop: {reason}"
    return (ctx.diagnostic(AIO001, node, what),)


RULES: Final = (on_graph(AIO001, ast.Call, _check_blocking),)
