"""USE: results are used. A pure call's result is all it does, and a failure returned as a
value is only handled if the caller looks at it. Core."""

import ast
import itertools
from collections.abc import Iterator
from typing import Final

from purist.config.model import ALL_ZONES
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
from purist.semantic.facts import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    as_class_object,
    as_named,
    as_union,
    is_callable,
)
from purist.semantic.properties import TypeJudge
from purist.semantic.purity import CallSite, PurityTable, is_pure
from purist.semantic.view import SemanticView
from purist.syntax.callgraph import call_site
from purist.syntax.context import FileContext
from purist.syntax.effects import MUTATING_METHODS
from purist.syntax.engine import Diagnostics, on_graph, on_typed

ADVANCES: Final = frozenset({"builtins.next", "builtins.iter"})
"""Pure by the allowlist, but called for what they do to an iterator."""
LIBRARY_MUTATORS: Final = frozenset(
    {
        "builtins.BaseException.add_note",
        "builtins.BaseException.with_traceback",
        "functools.update_wrapper",
    }
)
"""Library functions that change what they are given and return it, for chaining."""

USE001: Final = RuleMeta(
    id="USE001",
    title="The result of a pure call is used",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.GRAPH,
    why="a pure call does nothing but return its result, so dropping it is a mistake: "
    "`name.strip()` or `replace(order, paid=True)` on a line of its own changes nothing.",
    fix="use the result (`name = name.strip()`), or delete the call.",
)
USE002: Final = RuleMeta(
    id="USE002",
    title="Returned outcomes are handled",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a failure returned as a value (`Withdrawn | Insufficient`) is only handled if the "
    "caller looks at it; dropped, it is a swallowed exception.",
    fix="`match` on the result and handle each outcome; assign it to `_` if dropping it is "
    "really intended.",
)


def _in_try_body(node: ast.stmt, ctx: FileContext) -> bool:
    """`try: int(text) except ValueError: ...`, at any depth inside the `try` body: called
    to see whether it raises."""
    child: ast.AST = node
    for ancestor in ctx.ancestors(node):
        if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            return False
        if (
            isinstance(ancestor, ast.Try | ast.TryStar)
            and ancestor.handlers
            and child in ancestor.body
        ):
            return True
        child = ancestor
    return False


def _passes_function(
    call: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> bool:
    """`re.sub(pattern, record, text)`: a function given to the call, unless it is known to
    be pure, may be what the call is made for."""
    for argument in (*call.args, *(k.value for k in call.keywords)):
        if isinstance(argument, ast.Lambda):
            return True
        if not is_callable(view.type_of(argument)):
            continue
        definition = view.definition_of(argument)
        site = CallSite(definition, ast.unparse(argument), ctx.span(argument))
        if not is_pure(purity.of_call(site)):
            return True
    return False


def _may_have_effects(call: ast.Call) -> bool:
    """An argument with a call or comprehension in it: `list(map(save, rows))` is run for
    what `save` does, not for the list."""
    arguments = (*call.args, *(k.value for k in call.keywords))
    return any(
        isinstance(n, ast.Call | ast.GeneratorExp | ast.ListComp | ast.SetComp | ast.DictComp)
        for argument in arguments
        for n in ast.walk(argument)
    )


def _inputs_may_change(call: ast.Call, view: SemanticView) -> bool:
    """A mutable value goes in, as an argument or the receiver: the call may change it,
    which purity doesn't count (a method changing `self`, `insert(tree, x)`). Only with
    immutable inputs (`money.add(other)`) can a pure call do nothing but return. A module
    or a class (`Money.zero()`) has no type here, or an immutable one. An argument typed
    `Any` may be anything, an iterator `deque(it, maxlen=0)` drains included."""
    receiver = (call.func.value,) if isinstance(call.func, ast.Attribute) else ()
    receiver_types = tuple(view.type_of(r) for r in receiver)
    argument_types = tuple(view.type_of(a) for a in (*call.args, *(k.value for k in call.keywords)))
    judge = view.judge
    return any(
        t is not None and judge.mutable_reason(t) is not None for t in receiver_types
    ) or any(
        t is None or isinstance(t, AnyT) or judge.mutable_reason(t) is not None
        for t in argument_types
    )


def _aliased_method_of_mutable(call: ast.Call, callee: str, view: SemanticView) -> bool:
    """`write = self.file.write; write(text)`: a bound method saved under a local name,
    whose receiver is out of sight. Its class tells whether that receiver can change."""
    owner, _, method = callee.rpartition(".")
    return (
        isinstance(call.func, ast.Name)
        and method not in {"__init__", "__new__"}  # `map(...)` builds a value
        and owner in view.judge.classes
        and view.judge.mutable_reason(NamedT(owner)) is not None
    )


def _called_for_what_it_does(callee: str, purity: PurityTable) -> bool:
    """The project's function is a check (it raises: `PurityTable.checking`), or a library
    function changes what it is given."""
    if callee in purity.checking or callee in ADVANCES or callee in LIBRARY_MUTATORS:
        return True
    library = callee.split(".", maxsplit=1)[0] not in purity.first_party
    return library and callee.rsplit(".", 1)[-1] in MUTATING_METHODS


def _returns_something(t: TypeRef | None) -> bool:
    """A result worth keeping: not `None`, `NoReturn`, or a type nothing is known about."""
    return t is not None and not isinstance(t, NoneT | AnyT | UnknownT)


def _check_dropped_pure(
    node: ast.Expr, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    call = node.value
    if not isinstance(call, ast.Call) or _in_try_body(node, ctx):
        return ()
    returns = view.type_of(call)
    if not _returns_something(returns) or _outcomes(returns, view.judge):
        return ()  # an outcome union is USE002's
    built = as_class_object(view.type_of(call.func))
    if built is not None and built.fullname.split(".")[0] in purity.first_party:
        return ()  # building the project's object may register it, or check its arguments
    if _may_have_effects(call) or _inputs_may_change(call, view):
        return ()
    if _passes_function(call, ctx, view, purity):
        return ()
    function = ctx.enclosing_function(node)
    local = frozenset() if function is None else ctx.scope(function).local
    site = call_site(call, local, ctx, view)
    if site is None or site.callee is None or _called_for_what_it_does(site.callee, purity):
        return ()
    if _aliased_method_of_mutable(call, site.callee, view):
        return ()
    if not is_pure(purity.of_call(site)):
        return ()
    return (ctx.diagnostic(USE001, call, f"the result of pure `{site.shown}(...)` is dropped"),)


def _outcomes(t: TypeRef | None, judge: TypeJudge) -> tuple[str, ...]:
    """The first-party classes of a union of outcomes: two or more besides `None`."""
    union = as_union(t)
    if union is None:
        return ()
    members = tuple(m for m in union.members if m != NoneT())
    names = tuple(_first_party_class(m, judge) for m in members)
    if len(members) < 2 or None in names:
        return ()
    return tuple(name for name in names if name is not None)


def _first_party_class(t: TypeRef, judge: TypeJudge) -> str | None:
    match t:
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            first_party = facts is not None and (
                facts.module.split(".", maxsplit=1)[0] in judge.first_party
            )
            return name.rsplit(".", 1)[-1] if first_party else None
        case (
            TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return None


def _project_function(call: ast.Call, view: SemanticView) -> bool:
    """A call into the project's own code. A library method that returns stored values
    (`table.setdefault(key, default)`) can have a union type without returning outcomes."""
    callee = view.definition_of(call.func)
    return callee is not None and callee.split(".", maxsplit=1)[0] in view.judge.first_party


def _check_dropped_outcome(node: ast.Expr, ctx: FileContext, view: SemanticView) -> Diagnostics:
    value = node.value
    call = value.value if isinstance(value, ast.Await) else value
    if not isinstance(call, ast.Call) or not _project_function(call, view):
        return ()
    names = _outcomes(view.type_of(value), view.judge)
    if not names:
        return ()
    shown = ast.unparse(call.func)
    what = f"the outcome of `{shown}(...)` (`{' | '.join(names)}`) is dropped"
    return (ctx.diagnostic(USE002, call, what),)


USE003: Final = RuleMeta(
    id="USE003",
    title="One-pass iterators are used once",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a generator, `map`, `filter` or `zip` is used up by the first pass over it; the "
    "second sees nothing, with no error.",
    fix="make it a list (`rows = list(...)`) if it is needed twice, or build it again.",
)
ITERATORS: Final = frozenset({"typing.Iterator", "collections.abc.Iterator"})
REWINDABLE: Final = frozenset({"typing.IO", "io.IOBase", "_io._IOBase"})
"""Files iterate once too, but `seek(0)` starts them again."""
CONSUMERS: Final = frozenset(
    {
        f"builtins.{name}"
        for name in (
            "all",
            "any",
            "dict",
            "frozenset",
            "list",
            "max",
            "min",
            "set",
            "sorted",
            "sum",
            "tuple",
        )
    }
)
"""Functions that read their argument to the end (or, for `any` and `all`, part of it)."""
type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _check_iterator_reuse(node: Function, ctx: FileContext, view: SemanticView) -> Diagnostics:
    own = tuple(_own_nodes(node))
    stores: dict[str, list[ast.AST]] = {}
    for inner in own:
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store | ast.Del):
            stores.setdefault(inner.id, []).append(inner)
    found: list[Diagnostic] = []
    for inner in own:
        match inner:
            case (
                ast.Assign(targets=[ast.Name(id=name)], value=value)
                | ast.AnnAssign(target=ast.Name(id=name), value=ast.expr() as value)
            ) if (
                len(stores.get(name, ())) == 1
                and not _is_cursor(value, ctx)
                and _is_iterator(view.type_of(value), view)
            ):
                found.extend(_reuses(name, inner, own, ctx))
            case _:
                pass
    return tuple(found)


def _own_nodes(func: Function) -> Iterator[ast.AST]:
    """The nodes in `func`'s body, without the bodies of nested functions and classes."""
    pending: list[ast.AST] = list(func.body)
    while pending:
        node = pending.pop(0)
        yield node
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            pending.extend(ast.iter_child_nodes(node))


def _is_cursor(value: ast.expr, ctx: FileContext) -> bool:
    """`it = iter(xs)`: made an iterator on purpose, to be advanced from more than one
    place (an inner loop resuming where the outer one stopped)."""
    return isinstance(value, ast.Call) and ctx.qualified_name(value.func) == "builtins.iter"


def _is_iterator(t: TypeRef | None, view: SemanticView) -> bool:
    named = as_named(t)
    if named is None:
        return False
    facts = view.class_facts(named.fullname)
    names = (named.fullname,) if facts is None else facts.ancestors
    if any(name in REWINDABLE for name in names):
        return False
    return any(name in ITERATORS or name == "typing.Generator" for name in names)


def _reuses(
    name: str, binding: ast.stmt, own: tuple[ast.AST, ...], ctx: FileContext
) -> tuple[Diagnostic, ...]:
    """Uses of iterator `name` that come after another use in the same block, or that run
    again on each pass of a loop the binding is outside of."""
    uses = sorted(
        (n for n in own if isinstance(n, ast.Name) and n.id == name and _consumes(n, ctx)),
        key=lambda n: (n.lineno, n.col_offset),
    )
    found: list[Diagnostic] = []
    for index, use in enumerate(uses):
        earlier = next((u for u in uses[:index] if _before_in_block(u, use, ctx)), None)
        if earlier is not None:
            what = f"`{name}` is a one-pass iterator, already used up on line {earlier.lineno}"
            found.append(ctx.diagnostic(USE003, use, what))
        elif _repeats(use, binding, ctx):
            what = f"`{name}` is a one-pass iterator, used up by the loop's first pass"
            found.append(ctx.diagnostic(USE003, use, what))
    return tuple(found)


def _consumes(use: ast.Name, ctx: FileContext) -> bool:
    """`for x in it`, `[... for x in it]`, `*it`, `yield from it`, `list(it)`, `", ".join(it)`."""
    parent = ctx.parent(use)
    match parent:
        case ast.For(iter=it) | ast.AsyncFor(iter=it) | ast.comprehension(iter=it) if it is use:
            return True
        case ast.Starred() | ast.YieldFrom():
            return True
        case ast.Call(func=func, args=args) if use in args:
            consumer = ctx.qualified_name(func) in CONSUMERS
            return consumer or (isinstance(func, ast.Attribute) and func.attr == "join")
        case _:
            return False


def _statement(node: ast.AST, ctx: FileContext) -> ast.AST:
    """The statement `node` is in; for a loop's iterable, the loop."""
    return next((a for a in ctx.ancestors(node) if isinstance(a, ast.stmt)), node)


def _before_in_block(first: ast.Name, second: ast.Name, ctx: FileContext) -> bool:
    """`first` runs before `second` whenever `second` runs: in the same statement, or in
    an earlier statement of the same block."""
    a, b = _statement(first, ctx), _statement(second, ctx)
    if a is b:
        return True
    parent = ctx.parent(a)
    if parent is not ctx.parent(b):
        return False
    return any(
        isinstance(block, list) and a in block and b in block and block.index(a) < block.index(b)
        for block in (getattr(parent, f, None) for f in ("body", "orelse", "finalbody"))
    )


def _loops_over(loop: ast.For | ast.While, name: str) -> bool:
    """`for first in it:` around `for second in it:`: the outer loop shares the iterator,
    so it ends when the inner loop empties it, and there is no second pass."""
    return isinstance(loop, ast.For) and isinstance(loop.iter, ast.Name) and loop.iter.id == name


def _repeats(use: ast.Name, binding: ast.stmt, ctx: FileContext) -> bool:
    """`use` is inside a loop body that doesn't contain the binding: each pass after the
    first finds the iterator empty."""
    binding_loops = {a for a in ctx.ancestors(binding) if isinstance(a, ast.For | ast.While)}
    child: ast.AST = use
    in_function = itertools.takewhile(
        lambda a: not isinstance(a, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda),
        ctx.ancestors(use),
    )
    for ancestor in in_function:
        if (
            isinstance(ancestor, ast.For | ast.While)
            and child in ancestor.body
            and _loops_over(ancestor, use.id)
        ):
            return False  # the outer loop's own use is the one a repeat would report
        if (
            isinstance(ancestor, ast.For | ast.While)
            and ancestor not in binding_loops
            and child in ancestor.body
        ):
            return True
        child = ancestor
    return False


RULES: Final = (
    on_typed(USE003, ast.FunctionDef, _check_iterator_reuse),
    on_typed(USE003, ast.AsyncFunctionDef, _check_iterator_reuse),
    on_graph(USE001, ast.Expr, _check_dropped_pure),
    on_typed(USE002, ast.Expr, _check_dropped_outcome),
)
