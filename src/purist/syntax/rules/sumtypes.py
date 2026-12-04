"""SUM: closed types and exhaustive matching. Core."""

import ast
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, final

from purist.config.model import ALL_ZONES, ProjectKind, Zone
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
from purist.semantic.domains import domain_of_type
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
)
from purist.semantic.properties import TypeJudge
from purist.semantic.view import SemanticView
from purist.syntax.classes import class_entries, resolve_base
from purist.syntax.context import FileContext
from purist.syntax.engine import Diagnostics, on, on_typed
from purist.syntax.rules.coverage import match_decisions, missing_cases

PICKED_FROM: Final = 2
"""A check is picking variants when at least this many others share its default; with one
left, a two-case `match` says it as well as a helper would."""
NAMES_SHOWN: Final = 3
ASSERT_NEVER: Final = frozenset({"typing.assert_never", "typing_extensions.assert_never"})

SUM001: Final = RuleMeta(
    id="SUM001",
    title="No wildcard on a closed type",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a wildcard silently absorbs new variants, so adding one is never caught.",
    fix="list every variant; end with `case _: assert_never(x)` if you want a guard.",
)
SUM002: Final = RuleMeta(
    id="SUM002",
    title="Dispatch on a closed type uses `match`",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="`isinstance` checks and if/elif chains are not checked for exhaustiveness: a "
    "variant no branch tests falls through to code written for the others.",
    fix="use `match` with one `case` per variant.",
)
SUM003: Final = RuleMeta(
    id="SUM003",
    title="Class patterns need a closed type",
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="a match on an open first-party Protocol or ABC can never be exhaustive.",
    fix="type the subject as a union of the concrete classes: `type Shape = Circle | Square`. "
    "An ABC can stay as their base: it makes each class implement the methods, and the union "
    "makes each `match` handle each class.",
)
SUM005: Final = RuleMeta(
    id="SUM005",
    title="A match on a closed type handles every case",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a variant with no case falls through the match silently: a new outcome, or one "
    "forgotten, is never handled.",
    fix="add a `case` for each missing variant (mypy's message names them).",
)
SUM004: Final = RuleMeta(
    id="SUM004",
    title="Subclasses don't inherit mutable state",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a base class that holds state splits one object's state, and the code that keeps "
    "it consistent, across files: a change to the base can break a subclass without "
    "touching it.",
    fix="hold the stateful object as a field and pass in what varies (composition); for "
    "an interface, use a Protocol or an ABC without state.",
)


def _is_irrefutable(pattern: ast.pattern) -> bool:
    match pattern:
        case ast.MatchAs(pattern=None):
            return True
        case ast.MatchAs(pattern=ast.pattern() as inner):
            return _is_irrefutable(inner)
        case ast.MatchOr(patterns=alternatives):
            return any(_is_irrefutable(alternative) for alternative in alternatives)
        case _:
            return False


def _is_assert_never(body: Sequence[ast.stmt], ctx: FileContext) -> bool:
    match body:
        case [ast.Expr(value=ast.Call(func=func))]:
            return ctx.qualified_name(func) in ASSERT_NEVER
        case _:
            return False


def _one_class(t: TypeRef, judge: TypeJudge) -> bool:
    """A single class, not an enum or `bool`: a match on it can't miss a variant. mypy's
    complaint there is about a pattern it can't check (`__match_args__` it can't see)."""
    match t:
        case NamedT(fullname="builtins.bool"):
            return False
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            return facts is not None and not facts.is_enum
        case (
            UnionT()
            | TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return False


def _check_wildcard(node: ast.Match, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    subject = view.type_of(node.subject)
    if subject is None or not judge.is_closed(subject):
        return ()
    shown = judge.describe(subject)
    return tuple(
        ctx.diagnostic(SUM001, case.pattern, f"catch-all case on closed type `{shown}`")
        for case in node.cases
        if case.guard is None
        and _is_irrefutable(case.pattern)
        and not _is_assert_never(case.body, ctx)
    )


def _check_exhaustive(node: ast.Match, ctx: FileContext, view: SemanticView) -> Diagnostics:
    # An open subject can't be matched exhaustively; mypy's check is only ours on closed ones.
    if node.lineno not in view.types.inexhaustive_matches:
        return ()
    judge = view.judge
    subject = view.type_of(node.subject)
    if subject is None or not judge.is_closed(subject) or _one_class(subject, judge):
        return ()
    what = f"match on closed type `{judge.describe(subject)}` misses a variant"
    return (ctx.diagnostic(SUM005, node, what),)


def _check_tuple_exhaustive(node: ast.Match, ctx: FileContext, _: SemanticView) -> Diagnostics:
    """A `match` on a tuple of closed values: mypy's report only names the tuple's type,
    and it reports some complete matches, so purist works out what's missing itself. One
    finding per combination, so a new one isn't hidden by a baseline."""
    if not isinstance(node.subject, ast.Tuple):
        return ()
    subject = ast.unparse(node.subject)
    return tuple(
        ctx.diagnostic(
            SUM005,
            node,
            f"match on `{subject}` has no case for `{pattern}`",
            fix=f"add `case {pattern}:`; cases that do the same can share one or-pattern.",
            distinct=pattern,
        )
        for decision in match_decisions(node, ctx)
        for pattern in missing_cases(decision)
    )


def _check_tuple_wildcard(node: ast.Match, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """`_` in one position of a tuple pattern over an enum or `Literal`: a new member
    lands there unnoticed. Over a `bool` or `None` it can't absorb anything new."""
    if not isinstance(node.subject, ast.Tuple):
        return ()
    items = node.subject.elts
    closed = {
        i: shown
        for i, item in enumerate(items)
        if (shown := _absorbing_type(view.type_of(item), view.judge)) is not None
    }
    if not closed:
        return ()
    found: list[Diagnostic] = []
    for case in node.cases:
        if case.guard is not None or _is_assert_never(case.body, ctx):
            continue
        if _is_irrefutable(case.pattern):
            what = f"catch-all case on `{ast.unparse(node.subject)}`, which holds closed types"
            found.append(ctx.diagnostic(SUM001, case.pattern, what))
            continue
        for alternative in _alternatives(case.pattern):
            if not isinstance(alternative, ast.MatchSequence) or len(alternative.patterns) != len(
                items
            ):
                continue
            for index, shown in closed.items():
                position = alternative.patterns[index]
                if _is_irrefutable(position):
                    what = f"wildcard on `{ast.unparse(items[index])}` of closed type `{shown}`"
                    found.append(ctx.diagnostic(SUM001, position, what))
    return tuple(found)


def _alternatives(pattern: ast.pattern) -> tuple[ast.pattern, ...]:
    match pattern:
        case ast.MatchOr(patterns=alternatives):
            return tuple(a for alt in alternatives for a in _alternatives(alt))
        case ast.MatchAs(pattern=ast.pattern() as inner):
            return _alternatives(inner)
        case _:
            return (pattern,)


def _absorbing_type(t: TypeRef | None, judge: TypeJudge) -> str | None:
    """The type, for messages, if it is closed and could gain members: an enum or a
    `Literal`, not a `bool` or `None`."""
    domain = None if t is None else domain_of_type(t, judge)
    if t is None or domain is None or not domain.is_closed:
        return None
    if all(v.kind in {"bool", "NoneType"} for v in domain.values):
        return None
    return judge.describe(t)


def _variant_subject(test: ast.expr, ctx: FileContext, view: SemanticView) -> ast.expr | None:
    """`x` in `isinstance(x, C)`, `x is C.A`, or `x == "a"`.

    A comparison only tests a variant if the other side is one: a literal, `None`, or an
    enum member. `node == self.head` compares two objects.
    """
    match test:
        case ast.Call(func=func, args=[subject, _]) if (
            ctx.qualified_name(func) == "builtins.isinstance"
        ):
            return subject
        case ast.Compare(left=subject, ops=[ast.Is() | ast.Eq()], comparators=[variant]) if (
            _is_variant(variant, view)
        ):
            return subject
        case _:
            return None


def _is_variant(expr: ast.expr, view: SemanticView) -> bool:
    if isinstance(expr, ast.Constant):
        return True
    t = view.type_of(expr)
    match t:
        case LiteralT() | NoneT():
            return True
        case NamedT(fullname=name):
            facts = view.class_facts(name)
            return facts is not None and facts.is_enum
        case (
            None | TupleT() | UnionT() | CallableT() | TypeObjT() | TypeVarT() | AnyT() | UnknownT()
        ):
            return False


def _chain_subjects(node: ast.If, ctx: FileContext, view: SemanticView) -> tuple[str | None, ...]:
    subjects: list[str | None] = []
    current: ast.If | None = node
    while current is not None:
        subject = _variant_subject(current.test, ctx, view)
        subjects.append(None if subject is None else ast.unparse(subject))
        match current.orelse:
            case [ast.If() as nested]:
                current = nested
            case _:
                current = None
    return tuple(subjects)


def _check_if_dispatch(node: ast.If, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    parent = ctx.parent(node)
    if isinstance(parent, ast.If) and parent.orelse == [node]:
        return ()
    subjects = _chain_subjects(node, ctx, view)
    first = _variant_subject(node.test, ctx, view)
    if first is None or len(subjects) < 2 or len(set(subjects)) != 1:
        return ()
    subject_type = view.type_of(first)
    if subject_type is None or not judge.is_closed(subject_type):
        return ()
    what = (
        f"if/elif chain on `{ast.unparse(first)}` of closed type `{judge.describe(subject_type)}`"
    )
    return (ctx.diagnostic(SUM002, node, what),)


def _is_elif_test(node: ast.expr, ctx: FileContext) -> bool:
    """The test of an `elif`: its chain is reported once, at the `if`."""
    branch = ctx.parent(node)
    if not isinstance(branch, ast.If) or branch.test is not node:
        return False
    above = ctx.parent(branch)
    return isinstance(above, ast.If) and above.orelse == [branch]


def _check_isinstance(node: ast.Call, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """`isinstance(x, C)` deciding a branch, where `x` is a closed union. A guard (`if
    isinstance(r, Error): return r`) leaves the other variants to code that may handle
    only one of them, and nothing checks it does: a `match` names each variant, and SUM005
    checks it. A check that picks one variant and gives the rest a default (`if not
    isinstance(t, NamedT): return False`) is a choice made once for every caller: a
    function written as a full `match` makes it, and the call sites use it."""
    match node:
        case ast.Call(func=func, args=[subject, classes]) if (
            ctx.qualified_name(func) == "builtins.isinstance"
        ):
            pass
        case _:
            return ()
    branch = _branch(node, ctx)
    if branch is None or _is_elif_test(node, ctx) or _heads_reported_chain(node, ctx, view):
        return ()  # a property (`any(isinstance(m, X) ...)`) or an assertion, not dispatch
    union = _closed_union(view.type_of(subject), view.judge)
    # `type[P]` and `type[A | B]` arrive as `type[object]`: no class is named in the code.
    tested = _tested_classes(classes, view) - {"builtins.object"}
    if union is None or not tested:
        return ()  # an open subject, or a class chosen at run time (`kind: type[P]`)
    members = union.members
    judge = view.judge
    picked = tuple(m for m in members if _class_name(m) in tested)
    shown = " | ".join(judge.describe(m) for m in picked)
    if picked and len(members) - len(picked) >= PICKED_FROM and _picks(branch, ctx):
        others = len(members) - len(picked)
        what = (
            f"`isinstance` picks `{shown}` out of `{_union_name(union, judge)}`; the other "
            f"{others} variants share one default"
        )
        helper = view.picker(frozenset(members), frozenset(picked))
        return (ctx.diagnostic(SUM002, node, what, fix=_picker_fix(helper, union, picked, judge)),)
    what = f"`isinstance` on `{ast.unparse(subject)}` of closed type `{_union_name(union, judge)}`"
    rest = tuple(m for m in members if m not in picked)
    if picked and _exits(branch) and len(rest) > 1:
        named = " and ".join(f"`{judge.describe(m)}`" for m in rest)
        what += f"; {named if len(rest) <= NAMES_SHOWN else f'{len(rest)} variants'} continue"
        what += " past it"
    return (ctx.diagnostic(SUM002, node, what),)


def _closed_union(t: TypeRef | None, judge: TypeJudge) -> UnionT | None:
    match t:
        case UnionT() if judge.is_closed(t):
            return t
        case (
            UnionT()
            | NamedT()
            | TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return None


def _union_name(union: UnionT, judge: TypeJudge) -> str:
    """The union by its alias, or its first variants and how many there are."""
    if union.alias is not None or len(union.members) <= NAMES_SHOWN + 1:
        return judge.describe(union)
    first = " | ".join(judge.describe(m) for m in union.members[:NAMES_SHOWN])
    return f"{first} | ... ({len(union.members)} variants)"


def _picker_fix(
    helper: str | None, union: UnionT, picked: tuple[TypeRef, ...], judge: TypeJudge
) -> str:
    shown = " | ".join(judge.describe(m) for m in picked)
    if helper is not None:
        module, name = helper.rsplit(".", 1)
        return f"use `{name}(...)` from `{module}`, which matches every variant once."
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", judge.describe(picked[0])).lower()
    return (
        f"write the choice once, as a function that matches every variant: `def as_{name}("
        f"value: {judge.describe(union)}) -> {shown} | None`, and call it here."
    )


@final
@dataclass(frozen=True, slots=True)
class _Branch:
    """The statement or expression an `isinstance` decides, and whether its first branch
    runs when the test fails (`if not isinstance(...)`)."""

    node: ast.If | ast.IfExp | ast.While
    negated: bool


def _branch(node: ast.expr, ctx: FileContext) -> _Branch | None:
    """What `node` decides, alone or within `and`, `or` and `not`; None if it decides no
    branch."""
    current: ast.AST = node
    negated = False
    parent = ctx.parent(current)
    while isinstance(parent, ast.BoolOp | ast.UnaryOp):
        if isinstance(parent, ast.UnaryOp):
            if not isinstance(parent.op, ast.Not):
                return None
            negated = not negated
        current, parent = parent, ctx.parent(parent)
    if isinstance(parent, ast.If | ast.IfExp | ast.While) and parent.test is current:
        return _Branch(parent, negated)
    return None


def _picks(branch: _Branch, ctx: FileContext) -> bool:
    """Whether the variants the test doesn't name get a constant: `if not isinstance(t,
    C): return False`, `if isinstance(t, C): return ...` followed by `return None`, or
    `... if isinstance(t, C) else None`."""
    match branch.node:
        case ast.If(body=body, orelse=[]) if branch.negated:
            return _constant_exit(body)
        case ast.If(body=[*_, ast.Return() | ast.Continue() | ast.Break()], orelse=[]):
            after = _next_statement(branch.node, ctx)
            return after is not None and _constant_exit([after])
        case ast.IfExp(body=body, orelse=orelse):
            return _is_constant(body if branch.negated else orelse)
        case _:
            return False


def _exits(branch: _Branch) -> bool:
    """An `if` whose branch for the named variants leaves: the rest carry on after it."""
    match branch.node:
        case ast.If(body=[*_, ast.Return() | ast.Continue() | ast.Break() | ast.Raise()]):
            return not branch.negated
        case _:
            return False


def _constant_exit(body: Sequence[ast.stmt]) -> bool:
    match body:
        case [ast.Return(value=None) | ast.Continue() | ast.Break()]:
            return True
        case [ast.Return(value=ast.expr() as value)]:
            return _is_constant(value)
        case _:
            return False


def _is_constant(expr: ast.expr) -> bool:
    match expr:
        case ast.Constant() | ast.Tuple(elts=[]) | ast.List(elts=[]) | ast.Dict(keys=[]):
            return True
        case _:
            return False


def _next_statement(stmt: ast.stmt, ctx: FileContext) -> ast.stmt | None:
    parent = ctx.parent(stmt)
    blocks = (getattr(parent, field, None) for field in ("body", "orelse", "finalbody"))
    block = next(
        b for b in blocks if isinstance(b, list) and stmt in b
    )  # every statement is in one
    index = block.index(stmt)
    return block[index + 1] if index + 1 < len(block) else None


def _tested_classes(classes: ast.expr, view: SemanticView) -> frozenset[str]:
    """The classes `isinstance` tests for: `C`, `(A, B)` or `A | B`."""
    return frozenset(
        name
        for expr in ast.walk(classes)
        if isinstance(expr, ast.expr)
        for name in (_class_object(view.type_of(expr)),)
        if name is not None
    )


def _class_object(t: TypeRef | None) -> str | None:
    match t:
        case TypeObjT(fullname=name):
            return name
        case (
            NamedT()
            | TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
            | None
        ):
            return None


def _class_name(t: TypeRef) -> str | None:
    match t:
        case NamedT(fullname=name):
            return name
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


def _heads_reported_chain(node: ast.Call, ctx: FileContext, view: SemanticView) -> bool:
    """The test of an `if` that the chain check reports already."""
    branch = ctx.parent(node)
    return (
        isinstance(branch, ast.If)
        and branch.test is node
        and bool(_check_if_dispatch(branch, ctx, view))
    )


def _has_class_pattern(pattern: ast.pattern) -> bool:
    return any(isinstance(node, ast.MatchClass) for node in ast.walk(pattern))


def _open_first_party(t: TypeRef, judge: TypeJudge) -> str | None:
    match t:
        case NamedT(fullname=name):
            facts = judge.classes.get(name)
            first_party = facts is not None and (
                facts.module.split(".", maxsplit=1)[0] in judge.first_party
            )
            if facts is not None and first_party and (facts.is_protocol or facts.is_abstract):
                return name
            return None
        case UnionT(members=members):
            found = tuple(m for m in (_open_first_party(t, judge) for t in members) if m)
            return found[0] if found else None
        case (
            TupleT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | AnyT()
            | UnknownT()
        ):
            return None


def _check_open_subject(node: ast.Match, ctx: FileContext, view: SemanticView) -> Diagnostics:
    judge = view.judge
    if not any(_has_class_pattern(case.pattern) for case in node.cases):
        return ()
    subject = view.type_of(node.subject)
    open_type = None if subject is None else _open_first_party(subject, judge)
    if open_type is None:
        return ()
    return (ctx.diagnostic(SUM003, node, f"class patterns on open type `{open_type}`"),)


def _check_subclass(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    if not node.bases or ctx.config.kind is ProjectKind.LIBRARY:
        return ()  # subclassing a library's classes is how its users extend it
    index = ctx.index.merged(class_entries(ctx))
    found: list[Diagnostic] = []
    for base in node.bases:
        name = resolve_base(base, ctx)
        entry = None if name is None else index.classes.get(name)
        stateful = None if entry is None else entry.stateful_base(index)
        if entry is None or stateful is None:
            continue
        source = stateful.qualname.rsplit(".", maxsplit=1)[-1]
        what = f"`{node.name}` inherits mutable state from `{source}`"
        if stateful is not entry:
            what += f", through `{ast.unparse(base)}`"
        found.append(ctx.diagnostic(SUM004, node, what))
    return tuple(found)


RULES: Final = (
    on_typed(SUM001, ast.Match, _check_wildcard),
    on_typed(SUM002, ast.If, _check_if_dispatch),
    on_typed(SUM002, ast.Call, _check_isinstance),
    on_typed(SUM003, ast.Match, _check_open_subject),
    on(SUM004, ast.ClassDef, _check_subclass),
    on_typed(SUM005, ast.Match, _check_exhaustive),
    on_typed(SUM005, ast.Match, _check_tuple_exhaustive),
    on_typed(SUM001, ast.Match, _check_tuple_wildcard),
)
