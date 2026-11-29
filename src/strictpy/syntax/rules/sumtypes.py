"""SUM: closed types and exhaustive matching. Core."""

import ast
from collections.abc import Sequence
from typing import Final

from strictpy.config.model import ALL_ZONES, ProjectKind, Zone
from strictpy.model.diagnostics import Diagnostic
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
from strictpy.semantic.view import SemanticView
from strictpy.syntax.classes import base_name, class_entries
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import Diagnostics, on, on_typed

ASSERT_NEVER: Final = frozenset({"typing.assert_never", "typing_extensions.assert_never"})

SUM001: Final = RuleMeta(
    id="SUM001",
    title="No wildcard on a closed subject",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a wildcard silently absorbs new variants, so adding one is never caught.",
    fix="list every variant; end with `case _: assert_never(x)` if you want a guard.",
)
SUM002: Final = RuleMeta(
    id="SUM002",
    title="Dispatch on a closed type uses match",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="if/elif chains are not checked for exhaustiveness.",
    fix="use `match` with one `case` per variant.",
)
SUM003: Final = RuleMeta(
    id="SUM003",
    title="Class patterns need a closed subject",
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="a match on an open first-party Protocol or ABC can never be exhaustive.",
    fix="type the subject as a union of the concrete classes: `type Shape = Circle | Square`.",
)
SUM005: Final = RuleMeta(
    id="SUM005",
    title="A match on a closed type handles every variant",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a variant with no case falls through the match silently: a new outcome, or one "
    "forgotten, is never handled.",
    fix="add a `case` for each missing variant (mypy's message names them).",
)
SUM004: Final = RuleMeta(
    id="SUM004",
    title="No open class hierarchies",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="inheriting from a concrete class spreads behavior across files and keeps types open.",
    fix="share behavior by composition; model variants as a union of final classes; "
    "use a Protocol for interfaces.",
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
    if subject is None or not judge.is_closed(subject):
        return ()
    what = f"match on closed type `{judge.describe(subject)}` misses a variant"
    return (ctx.diagnostic(SUM005, node, what),)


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


def _resolve_base(base: ast.expr, ctx: FileContext) -> str | None:
    target = base.value if isinstance(base, ast.Subscript) else base
    if isinstance(target, ast.Name) and target.id not in ctx.imports:
        return f"{ctx.module}.{target.id}"
    return base_name(base, ctx)


def _check_subclass(node: ast.ClassDef, ctx: FileContext) -> Diagnostics:
    if not node.bases or ctx.config.kind is ProjectKind.LIBRARY:
        return ()  # subclassing a library's classes is how its users extend it
    index = ctx.index.merged(class_entries(ctx))
    found: list[Diagnostic] = []
    for base in node.bases:
        name = _resolve_base(base, ctx)
        entry = None if name is None else index.classes.get(name)
        if entry is not None and not entry.subclassable:
            what = f"`{node.name}` inherits from {entry.kind.value} `{ast.unparse(base)}`"
            found.append(ctx.diagnostic(SUM004, node, what))
    return tuple(found)


RULES: Final = (
    on_typed(SUM001, ast.Match, _check_wildcard),
    on_typed(SUM002, ast.If, _check_if_dispatch),
    on_typed(SUM003, ast.Match, _check_open_subject),
    on(SUM004, ast.ClassDef, _check_subclass),
    on_typed(SUM005, ast.Match, _check_exhaustive),
)
