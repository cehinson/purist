"""USE: results are used. A pure call's result is all it does, and a failure returned as a
value is only handled if the caller looks at it. Core."""

import ast
from typing import Final

from strictpy.config.model import ALL_ZONES
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.facts import (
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
)
from strictpy.semantic.properties import TypeJudge
from strictpy.semantic.purity import CallSite, Pure, PurityTable
from strictpy.semantic.view import SemanticView
from strictpy.syntax.callgraph import call_site
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import MUTATING_METHODS
from strictpy.syntax.engine import Diagnostics, on_graph, on_typed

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
        if not isinstance(view.type_of(argument), CallableT):
            continue
        definition = view.definition_of(argument)
        site = CallSite(definition, ast.unparse(argument), ctx.span(argument))
        if not isinstance(purity.of_call(site), Pure):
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
    or a class (`Money.zero()`) has no type here, or an immutable one."""
    receiver = (call.func.value,) if isinstance(call.func, ast.Attribute) else ()
    receiver_types = tuple(view.type_of(r) for r in receiver)
    argument_types = tuple(view.type_of(a) for a in (*call.args, *(k.value for k in call.keywords)))
    judge = view.judge
    return any(
        t is not None and judge.mutable_reason(t) is not None for t in receiver_types
    ) or any(t is None or judge.mutable_reason(t) is not None for t in argument_types)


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
    built = view.type_of(call.func)
    if isinstance(built, TypeObjT) and built.fullname.split(".")[0] in purity.first_party:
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
    if not isinstance(purity.of_call(site), Pure):
        return ()
    return (ctx.diagnostic(USE001, call, f"the result of pure `{site.shown}(...)` is dropped"),)


def _outcomes(t: TypeRef | None, judge: TypeJudge) -> tuple[str, ...]:
    """The first-party classes of a union of outcomes: two or more besides `None`."""
    if not isinstance(t, UnionT):
        return ()
    members = tuple(m for m in t.members if not isinstance(m, NoneT))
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


RULES: Final = (
    on_graph(USE001, ast.Expr, _check_dropped_pure),
    on_typed(USE002, ast.Expr, _check_dropped_outcome),
)
