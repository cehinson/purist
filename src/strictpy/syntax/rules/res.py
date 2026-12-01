"""RES: anything with a lifetime is managed by a context manager, and tasks by a
`TaskGroup`. Core."""

import ast
import itertools
from typing import Final

from strictpy.config.model import ALL_ZONES, Zone
from strictpy.model.diagnostics import Autofix, Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import NamedT
from strictpy.semantic.purity import PurityTable
from strictpy.semantic.view import SemanticView
from strictpy.syntax.context import FileContext, FunctionNode
from strictpy.syntax.engine import Diagnostics, on, on_graph, on_typed
from strictpy.syntax.read_fix import read_fix

RES001: Final = RuleMeta(
    id="RES001",
    title="Resources are closed by `with`",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a resource closed by hand, or by the garbage collector, leaks when an exception "
    "skips the close.",
    fix="open it in a `with` block (`async with` for async resources), or enter it on a "
    "`contextlib.ExitStack`.",
)
RES002: Final = RuleMeta(
    id="RES002",
    title="No manual close or release",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="`with` closes on every path, including exceptions, in one line.",
    fix="use `with` instead (`contextlib.closing(x)` for objects that only have `close()`).",
)
RES003: Final = RuleMeta(
    id="RES003",
    in_tests=False,
    title="Classes that close are context managers",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="if a class has a lifetime, callers should be able to manage it with `with`.",
    fix="add `__enter__` returning self and `__exit__` calling `close()` "
    "(`__aenter__`/`__aexit__` for `aclose()`), or subclass `contextlib.AbstractContextManager`.",
)

RES004: Final = RuleMeta(
    id="RES004",
    in_tests=False,
    title="Tasks are owned by a TaskGroup",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a task outlives the code that started it: if that code fails before awaiting it, "
    "the task runs on unseen, and a task nothing holds may be garbage collected mid-run.",
    fix="start it with `tg.create_task(...)` inside `async with asyncio.TaskGroup() as tg:`, "
    "which waits for every task and cancels the rest when one fails.",
)

RES005: Final = RuleMeta(
    id="RES005",
    in_tests=False,
    title="Threads and processes are joined",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a thread or process nothing joins outlives the code that started it: its errors "
    "go unseen, and at exit it is waited for, or killed mid-work if it is a daemon.",
    fix="submit the work to `with ThreadPoolExecutor() as pool:` (or `ProcessPoolExecutor`), "
    "or keep the thread and `join()` it.",
)
RES006: Final = RuleMeta(
    id="RES006",
    in_tests=False,
    title="Async generators that clean up are closed",
    zones=ALL_ZONES,
    level=Level.GRAPH,
    why="leaving an `async for` early leaves the generator suspended at its `yield`: its "
    "`finally` and `async with` exits run later, when it is garbage collected, maybe in "
    "another task or never.",
    fix="`async with contextlib.aclosing(gen(...)) as items:` then `async for item in items:`.",
)
RES007: Final = RuleMeta(
    id="RES007",
    in_tests=False,
    title="No `__del__` without a context manager",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="`__del__` runs when the garbage collector gets to it: late, on any thread, not at "
    "all at exit, and an exception in it is only printed.",
    fix="release in `__exit__` (a context manager), or register cleanup with "
    "`weakref.finalize(self, ...)`.",
)

THREAD_CLASSES: Final = frozenset({"threading.Thread", "multiprocessing.process.BaseProcess"})
TASK_STARTERS: Final = frozenset(
    {
        "asyncio.create_task",
        "asyncio.ensure_future",
        "asyncio.tasks.create_task",
        "asyncio.tasks.ensure_future",
        "asyncio.events.AbstractEventLoop.create_task",
        "asyncio.base_events.BaseEventLoop.create_task",
    }
)
"""Calls that start a task no `TaskGroup` owns (`TaskGroup.create_task` is not one)."""
TASK_WAITERS: Final = frozenset(
    {
        "asyncio.gather",
        "asyncio.wait",
        "asyncio.wait_for",
        "asyncio.shield",
        "asyncio.as_completed",
        "asyncio.tasks.gather",
        "asyncio.tasks.wait",
        "asyncio.tasks.wait_for",
        "asyncio.tasks.shield",
        "asyncio.tasks.as_completed",
    }
)
"""Functions that wait for the tasks they are given: the caller still owns them."""

RELEASE_METHODS: Final = frozenset(
    {"close", "aclose", "release", "shutdown", "cleanup", "terminate", "unlock"}
)
ENTERING_METHODS: Final = frozenset(
    {"enter_context", "enter_async_context", "push", "push_async_exit"}
)
"""`ExitStack` methods that take over closing what they are given."""
CLOSING_WRAPPERS: Final = frozenset({"contextlib.closing", "contextlib.aclosing"})
CONTEXT_MANAGER_DECORATORS: Final = frozenset(
    {"contextlib.contextmanager", "contextlib.asynccontextmanager"}
)
CLASS_CLOSE_METHODS: Final = frozenset({"close", "aclose", "shutdown"})
ENTER_METHODS: Final = frozenset({"__enter__", "__aenter__"})
EXIT_METHODS: Final = frozenset({"__exit__", "__aexit__"})
LOOKUP_PREFIXES: Final = ("get", "current", "find", "lookup")
"""Functions named like this return an existing resource; they don't open a new one."""


# --- RES001 -----------------------------------------------------------------------------


def _check_resource(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    if _looks_up(node, ctx):
        return ()
    expr: ast.expr = node
    parent = ctx.parent(node)
    if isinstance(parent, ast.Await):
        expr, parent = parent, ctx.parent(parent)
    t = view.type_of(expr)
    if t is None or not view.judge.is_resource(t):
        return ()
    shown = f"{ast.unparse(node.func)}(...)"
    match parent:
        case ast.withitem() if view.judge.with_leaves_open(t):
            what = f"`with {shown}` ends a transaction but does not close it"
            fix = f"use `with contextlib.closing({shown}) as ...:`."
            return (ctx.diagnostic(RES001, node, what, fix=fix),)
        case (
            ast.Assign(targets=[ast.Name(id=name)], value=value)
            | ast.AnnAssign(target=ast.Name(id=name), value=value)
        ) if value is expr and not _expected_to_raise(parent, ctx):
            return _check_local(name, parent, ctx)
        case ast.Attribute(value=value, attr=attr) if value is expr:
            if attr in RELEASE_METHODS or _chain_continues(parent, ctx, view):
                return ()  # `make().close()`; `with engine.connect().options() as c:`
            return (_temporary(node, shown, ctx, read_fix(node, ctx, view)),)
        case ast.For(iter=it) | ast.AsyncFor(iter=it) | ast.comprehension(iter=it) if it is expr:
            return (_temporary(node, shown, ctx),)
        case ast.Expr() if not _expected_to_raise(parent, ctx):
            return (_temporary(node, shown, ctx),)
        case _:
            return ()  # entered, returned, passed on, or stored: someone else closes it


def _looks_up(node: ast.Call, ctx: FileContext) -> bool:
    """A call that returns a resource someone else owns, rather than opening a new one.

    - `stack.enter_context(x)` returns x, which the stack now closes;
    - `inner.__enter__()` is a context manager delegating to the one it wraps;
    - `get_client()`, `current_session()`, `find_pool()`: lookups, by name;
    - `self._transport_for(url)`: an object's methods hand out what the object owns.
    """
    match node.func:
        case ast.Attribute(attr=attr) if attr in ENTERING_METHODS | ENTER_METHODS:
            return True
        case ast.Attribute(value=ast.Name(id=receiver)) if receiver == _receiver(node, ctx):
            return True
        case ast.Attribute(attr=name) | ast.Name(id=name):
            return name.lstrip("_").startswith(LOOKUP_PREFIXES)
        case _:
            return False


def _receiver(node: ast.AST, ctx: FileContext) -> str | None:
    """`self` (or whatever the first parameter is called) in the method around `node`."""
    function = ctx.enclosing_function(node)
    if function is None or not ctx.is_method(function):
        return None
    positional = (*function.args.posonlyargs, *function.args.args)
    return positional[0].arg if positional else None


def _chain_continues(attribute: ast.Attribute, ctx: FileContext, view: SemanticView) -> bool:
    """`make().options(...)` returns a resource too; that outer call is checked instead."""
    call = ctx.parent(attribute)
    t = view.type_of(call) if isinstance(call, ast.Call) else None
    return t is not None and view.judge.is_resource(t)


def _expected_to_raise(stmt: ast.stmt, ctx: FileContext) -> bool:
    """Inside `with pytest.raises(...)` or `with self.assertRaises(...)`."""
    return any(
        ctx.qualified_name(item.context_expr.func) == "pytest.raises"
        or (
            isinstance(item.context_expr.func, ast.Attribute)
            and item.context_expr.func.attr.startswith("assertRaises")
        )
        for ancestor in ctx.ancestors(stmt)
        if isinstance(ancestor, ast.With)
        for item in ancestor.items
        if isinstance(item.context_expr, ast.Call)
    )


def _temporary(
    node: ast.Call, shown: str, ctx: FileContext, autofix: Autofix | None = None
) -> Diagnostic:
    what = f"`{shown}` is used without being closed"
    if ctx.qualified_name(node.func) == "builtins.open":
        fix = "use `Path(...).read_text()` or `write_text()` (or the bytes versions), or `with`."
        return ctx.diagnostic(RES001, node, what, fix=fix, autofix=autofix)
    return ctx.diagnostic(RES001, node, what)


def _check_local(name: str, binding: ast.stmt, ctx: FileContext) -> Diagnostics:
    """A local holding a resource must be entered, handed to an ExitStack, or handed off."""
    function = ctx.enclosing_function(binding)
    if function is None:
        return ()  # module level: a framework global or the root's decision
    if _closed_in_finally(name, function):
        return ()  # RES002 reports the `finally`
    if not _kept_here(name, function, ctx, task=False):
        return ()
    what = f"`{name}` is opened here but not closed by `with`"
    return (ctx.diagnostic(RES001, binding, what),)


def _kept_here(name: str, function: FunctionNode, ctx: FileContext, *, task: bool) -> bool:
    """Every use of local `name` keeps it in `function`: nothing manages it or takes it."""
    uses = tuple(
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load)
    )
    kinds = {_use_kind(use, function, ctx, task=task) for use in uses}
    return not kinds & {"managed", "escapes"}


def _use_kind(use: ast.Name, function: FunctionNode, ctx: FileContext, *, task: bool) -> str:
    """How one use of a resource local treats it: "managed", "escapes", or "used". For a
    `task`, awaiting it or waiting for it with `asyncio.gather` and the like is a use."""
    if ctx.enclosing_function(use) is not function:
        return "escapes"  # captured by a nested function
    in_statement = itertools.takewhile(
        lambda ancestor: not isinstance(ancestor, ast.stmt), ctx.ancestors(use)
    )
    if any(isinstance(ancestor, ast.withitem) for ancestor in in_statement):
        return "managed"  # `with x:`, `with closing(x):`
    parent = ctx.parent(use)
    call = ctx.parent(parent) if isinstance(parent, ast.keyword) else parent
    match parent:
        case ast.Attribute(value=value) if value is use:
            return "used"
        case ast.Call(func=func) if func is use:
            return "used"
        case ast.Compare() | ast.BoolOp() | ast.UnaryOp():
            return "used"  # `conn is not None`, `not conn`: looking at it keeps it here
        case ast.If(test=test) | ast.While(test=test) | ast.IfExp(test=test) if test is use:
            return "used"
        case ast.Await() if task:
            return "used"
        case ast.Call() | ast.keyword() if (
            task and isinstance(call, ast.Call) and _waits(call, ctx)
        ):
            return "used"
        case ast.Call() | ast.keyword() if isinstance(call, ast.Call):
            return _argument_kind(call, ctx)
        case ast.Yield() if _lends(function, ctx):
            return "used"  # the `with` block borrows it; the function still closes it
        case _:
            return "escapes"  # returned, yielded, stored, compared, ...


def _lends(function: FunctionNode, ctx: FileContext) -> bool:
    """A `@contextmanager` or `@asynccontextmanager` function: what it yields is lent to
    the `with` block, and comes back to be closed when the block ends."""
    return any(
        ctx.qualified_name(decorator) in CONTEXT_MANAGER_DECORATORS
        for decorator in function.decorator_list
    )


def _argument_kind(call: ast.Call, ctx: FileContext) -> str:
    if isinstance(call.func, ast.Attribute) and call.func.attr in ENTERING_METHODS:
        return "managed"
    if ctx.qualified_name(call.func) in CLOSING_WRAPPERS:
        return "managed"
    # The composition root owns what it opens; services it is passed to only borrow it.
    return "used" if ctx.zone is Zone.ROOT else "escapes"


def _closed_in_finally(name: str, function: FunctionNode) -> bool:
    return any(
        receiver == name
        for node in ast.walk(function)
        if isinstance(node, ast.Try | ast.TryStar)
        for receiver, _ in (_release(stmt) for stmt in node.finalbody)
    )


# --- RES002 -----------------------------------------------------------------------------


def _release(stmt: ast.stmt) -> tuple[str | None, str]:
    """(name, method) for `name.close()` or `await name.aclose()` statements.

    Calls with positional arguments, like `os.close(fd)`, are module functions, not methods.
    """
    match stmt:
        case ast.Expr(
            value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method), args=[])
        ):
            pass
        case ast.Expr(
            value=ast.Await(
                value=ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method), args=[])
            )
        ):
            pass
        case _:
            return (None, "")
    return (name, method) if method in RELEASE_METHODS else (None, "")


def _check_finally(node: ast.Try | ast.TryStar, ctx: FileContext) -> Diagnostics:
    found: list[Diagnostic] = []
    for stmt in node.finalbody:
        name, method = _release(stmt)
        if name is not None:
            what = f"`{name}.{method}()` in `finally`"
            if _with_leaves_open(stmt, ctx):
                # sqlite3: `with conn:` commits or rolls back, and leaves it open.
                fix = f"use `with contextlib.closing({name}):` instead."
            else:
                fix = f"use `with {name}:` (or `with contextlib.closing({name}):`) instead."
            found.append(ctx.diagnostic(RES002, stmt, what, fix=fix))
    return tuple(found)


def _with_leaves_open(stmt: ast.stmt, ctx: FileContext) -> bool:
    """The released object's own `with` doesn't close it (a sqlite3 connection)."""
    view = ctx.semantic
    receiver = next(
        (n.value for n in ast.walk(stmt) if isinstance(n, ast.Attribute)),
        None,
    )
    t = None if view is None or receiver is None else view.type_of(receiver)
    return view is not None and t is not None and view.judge.with_leaves_open(t)


def _check_acquire(node: ast.Expr, ctx: FileContext) -> Diagnostics:
    match node.value:
        case ast.Call(func=ast.Attribute(value=receiver, attr="acquire")):
            pass
        case _:
            return ()
    function = ctx.enclosing_function(node)
    if function is not None and function.name in ENTER_METHODS | EXIT_METHODS:
        return ()  # the class is the context manager: its `__enter__` acquires
    shown = ast.unparse(receiver)
    if _released_in_next_finally(node, shown, ctx):
        return ()  # the `finally` is reported instead
    fix = f"use `with {shown}:`."
    return (ctx.diagnostic(RES002, node, f"`{shown}.acquire()` without `with`", fix=fix),)


def _released_in_next_finally(node: ast.Expr, shown: str, ctx: FileContext) -> bool:
    parent = ctx.parent(node)
    body = getattr(parent, "body", ())
    following = next(
        (body[i + 1] for i, stmt in enumerate(body) if stmt is node and i + 1 < len(body)),
        None,
    )
    return isinstance(following, ast.Try | ast.TryStar) and any(
        name == shown for name, _ in map(_release, following.finalbody)
    )


# --- RES004 -----------------------------------------------------------------------------


def _check_task(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """A task started outside a `TaskGroup` and kept by the function that started it:
    dropped, or held in a local that is only awaited, cancelled or waited for. A task
    returned, stored or passed on belongs to whoever takes it."""
    if not _starts_task(node.func, ctx, view):
        return ()
    shown = f"{ast.unparse(node.func)}(...)"
    match ctx.parent(node):
        case ast.Expr():
            what = f"the task `{shown}` starts is dropped: nothing waits for it"
            return (ctx.diagnostic(RES004, node, what),)
        case (
            ast.Assign(targets=[ast.Name(id=name)], value=value)
            | ast.AnnAssign(target=ast.Name(id=name), value=value)
        ) as binding if value is node:
            function = ctx.enclosing_function(binding)
            if function is None or _finished_in_finally(name, function):
                return ()  # cancelled or awaited on every path: a background task's shape
            if not _kept_here(name, function, ctx, task=True):
                return ()
            what = f"task `{name}` is started outside a `TaskGroup`"
            return (ctx.diagnostic(RES004, binding, what),)
        case _:
            return ()


def _finished_in_finally(name: str, function: FunctionNode) -> bool:
    """`finally: task.cancel()`, `await task` or `await asyncio.gather(task, ...)`."""
    return any(
        isinstance(node, ast.Name) and node.id == name
        for block in ast.walk(function)
        if isinstance(block, ast.Try | ast.TryStar)
        for stmt in block.finalbody
        for node in ast.walk(stmt)
    )


def _starts_task(func: ast.expr, ctx: FileContext, view: SemanticView) -> bool:
    return any(
        name in TASK_STARTERS for name in (ctx.qualified_name(func), view.definition_of(func))
    )


def _waits(call: ast.Call, ctx: FileContext) -> bool:
    """`asyncio.gather(task, ...)` and the like: they wait for the tasks they are given."""
    view = ctx.semantic
    definition = None if view is None else view.definition_of(call.func)
    return any(name in TASK_WAITERS for name in (ctx.qualified_name(call.func), definition))


# --- RES005 -----------------------------------------------------------------------------


def _check_thread(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """A thread or process started and dropped, or kept in a local nothing joins."""
    t = view.type_of(node)
    facts = view.class_facts(t.fullname) if isinstance(t, NamedT) else None
    if facts is None or not THREAD_CLASSES & set(facts.ancestors):
        return ()
    kind = "process" if "multiprocessing.process.BaseProcess" in facts.ancestors else "thread"
    if _daemon_keyword(node):
        return ()  # `daemon=True` says on purpose: don't wait for it
    match ctx.parent(node):
        case ast.Attribute(attr="start", value=value) if value is node:
            what = f"the {kind} `{ast.unparse(node.func)}(...)` starts is never joined"
            return (ctx.diagnostic(RES005, node, what),)
        case (
            ast.Assign(targets=[ast.Name(id=name)], value=value)
            | ast.AnnAssign(target=ast.Name(id=name), value=value)
        ) as binding if value is node:
            function = ctx.enclosing_function(binding)
            if function is None or _joins(name, function) or _made_daemon(name, function):
                return ()
            if not _kept_here(name, function, ctx, task=False):
                return ()
            what = f"{kind} `{name}` is started here but never joined"
            return (ctx.diagnostic(RES005, binding, what),)
        case _:
            return ()


def _daemon_keyword(call: ast.Call) -> bool:
    return any(
        k.arg == "daemon" and isinstance(k.value, ast.Constant) and k.value.value is True
        for k in call.keywords
    )


def _made_daemon(name: str, function: FunctionNode) -> bool:
    """`thread.daemon = True`."""
    return any(
        isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and node.value.value is True
        and any(
            isinstance(t, ast.Attribute)
            and t.attr == "daemon"
            and isinstance(t.value, ast.Name)
            and t.value.id == name
            for t in node.targets
        )
        for node in ast.walk(function)
    )


def _joins(name: str, function: FunctionNode) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "join"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == name
        for node in ast.walk(function)
    )


# --- RES006 -----------------------------------------------------------------------------


def _check_early_exit(
    node: ast.AsyncFor, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    """`async for` straight over a call to an async generator that cleans up after a
    `yield`, with a `break`, `return` or `raise` in the loop."""
    if not isinstance(node.iter, ast.Call):
        return ()
    callee = view.definition_of(node.iter.func)
    if callee not in purity.cleaning_generators or not _leaves_early(node):
        return ()
    shown = f"{ast.unparse(node.iter.func)}(...)"
    what = f"the loop over `{shown}` can stop early, leaving the generator's cleanup to the GC"
    return (ctx.diagnostic(RES006, node.iter, what),)


def _leaves_early(loop: ast.AsyncFor) -> bool:
    """A `break` of this loop, or a `return` or `raise`, in its body."""
    pending: list[ast.AST] = list(loop.body)
    while pending:
        node = pending.pop()
        match node:
            case ast.Break() | ast.Return() | ast.Raise():
                return True
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.Lambda() | ast.ClassDef():
                pass
            case ast.For() | ast.AsyncFor() | ast.While():
                # Their `break`s leave them, not this loop.
                pending.extend(n for n in ast.walk(node) if isinstance(n, ast.Return | ast.Raise))
            case _:
                pending.extend(ast.iter_child_nodes(node))
    return False


# --- RES007 -----------------------------------------------------------------------------


def _check_finalizer(node: ast.FunctionDef, ctx: FileContext) -> Diagnostics:
    cls = ctx.parent(node)
    if node.name != "__del__" or not isinstance(cls, ast.ClassDef):
        return ()
    own = {s.name for s in cls.body if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)}
    if own & (EXIT_METHODS | CLASS_CLOSE_METHODS):
        return ()  # a backstop for callers who forget: `with` or `close()` is the way in
    return (ctx.diagnostic(RES007, node, "`__del__` releases what a context manager should"),)


# --- RES003 -----------------------------------------------------------------------------


def _check_closeable_class(node: ast.ClassDef, ctx: FileContext, view: SemanticView) -> Diagnostics:
    own = {
        stmt.name for stmt in node.body if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    closers = sorted(own & CLASS_CLOSE_METHODS)
    fullname = ctx.class_fullname(node)
    facts = None if fullname is None else view.class_facts(fullname)
    if not closers or facts is None or facts.is_protocol or facts.methods & ENTER_METHODS:
        return ()
    what = f"`{node.name}` has `{closers[0]}()` but is not a context manager"
    return (ctx.diagnostic(RES003, node, what),)


RULES: Final = (
    on_typed(RES001, ast.Call, _check_resource),
    on(RES002, ast.Try, _check_finally),
    on(RES002, ast.TryStar, _check_finally),
    on(RES002, ast.Expr, _check_acquire),
    on_typed(RES003, ast.ClassDef, _check_closeable_class),
    on_typed(RES004, ast.Call, _check_task),
    on_typed(RES005, ast.Call, _check_thread),
    on_graph(RES006, ast.AsyncFor, _check_early_exit),
    on(RES007, ast.FunctionDef, _check_finalizer),
)
