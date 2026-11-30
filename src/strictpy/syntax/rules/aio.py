"""AIO: async code doesn't block the event loop. Shell."""

import ast
from typing import Final

from strictpy.config.model import Zone
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import NamedT
from strictpy.semantic.purity import PurityTable, is_blocking_call
from strictpy.semantic.view import SemanticView
from strictpy.syntax.callgraph import call_site
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import BLOCKING_CALLS
from strictpy.syntax.engine import Diagnostics, on_graph, on_typed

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


def _blocking_reason(
    call: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> str | None:
    name = ctx.qualified_name(call.func)
    if name in BLOCKING_CALLS:
        return f"calls `{name.removeprefix('builtins.')}()`"
    function = ctx.enclosing_function(call)
    local = frozenset() if function is None else ctx.scope(function).local
    site = call_site(call, local, ctx, view)
    if site is None or site.callee is None:
        return None
    path = purity.blocking.get(site.callee)
    if path is not None:
        return path.shown()
    # The project's own functions are judged by `blocking`, library calls by their module.
    blocks = is_blocking_call(site.callee, purity.allowlist)
    return f"calls `{site.callee}`" if blocks else None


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


AIO002: Final = RuleMeta(
    id="AIO002",
    title="No threading lock held across `await`",
    zones=frozenset({Zone.SHELL, Zone.ROOT}),
    level=Level.TYPED,
    why="while one task waits with the lock held, any other task that asks for it blocks "
    "the whole event loop, which can never get back to the task holding it: a deadlock.",
    fix="use `asyncio.Lock` with `async with`, or release the lock before awaiting.",
)
THREAD_LOCKS: Final = frozenset(
    {
        "_thread.LockType",
        "_thread.RLock",
        "_thread.lock",
        "threading.BoundedSemaphore",
        "threading.Condition",
        "threading.Semaphore",
        "threading._RLock",
        "multiprocessing.synchronize.BoundedSemaphore",
        "multiprocessing.synchronize.Condition",
        "multiprocessing.synchronize.Lock",
        "multiprocessing.synchronize.RLock",
        "multiprocessing.synchronize.Semaphore",
    }
)


def _check_lock_across_await(node: ast.With, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if not isinstance(ctx.enclosing_scope(node), ast.AsyncFunctionDef) or not _awaits(node):
        return ()
    return tuple(
        ctx.diagnostic(
            AIO002,
            item.context_expr,
            f"`with {ast.unparse(item.context_expr)}:` holds a threading lock across `await`",
        )
        for item in node.items
        if isinstance(t := view.type_of(item.context_expr), NamedT) and t.fullname in THREAD_LOCKS
    )


def _awaits(node: ast.With) -> bool:
    """An `await`, `async for` or `async with` in the block, outside nested functions."""
    pending: list[ast.AST] = list(node.body)
    while pending:
        inner = pending.pop()
        match inner:
            case ast.Await() | ast.AsyncFor() | ast.AsyncWith():
                return True
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.Lambda() | ast.ClassDef():
                pass
            case _:
                pending.extend(ast.iter_child_nodes(inner))
    return False


RULES: Final = (
    on_graph(AIO001, ast.Call, _check_blocking),
    on_typed(AIO002, ast.With, _check_lock_across_await),
)
