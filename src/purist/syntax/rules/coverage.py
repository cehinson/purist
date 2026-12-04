"""CAS: every state reaches a branch written for it, and every branch some state. Core.

Each rule reads one thing off a decision's table (`syntax.decisions`): a branch no state
reaches, combinations that fall to a default nobody wrote for them, or a gap between
thresholds.
"""

import ast
import dataclasses
from collections.abc import Callable, Iterator, Sequence
from typing import Final

from purist.config.model import ALL_ZONES
from purist.model.diagnostics import Diagnostic, unreachable_cause
from purist.model.rules import Level, RuleMeta
from purist.semantic.coverage import (
    All,
    AnyOf,
    Columns,
    Compare,
    Condition,
    Eq,
    Formula,
    Not,
    NumberRange,
    Other,
    Partition,
    Point,
    Row,
    Table,
    Threshold,
    conditions,
    cut_of,
    locations,
)
from purist.semantic.domains import Value
from purist.semantic.view import SemanticView
from purist.syntax.context import FileContext, FunctionNode
from purist.syntax.decisions import COMPARISONS, Decision, Default, DefaultKind, decisions
from purist.syntax.engine import Diagnostics, SyntaxRule
from purist.syntax.values import field_of, literal_value

CAS001: Final = RuleMeta(
    id="CAS001",
    title="Every branch is reachable",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="a branch no value can reach is dead code that reads as live: the tests are in the "
    "wrong order, or one says something other than what was meant.",
    fix="put the narrower test first, or remove the branch.",
    opt_in=True,
)
CAS002: Final = RuleMeta(
    id="CAS002",
    title="A decision that lists combinations lists all of them",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="the branches name combinations of values one by one, and the ones left out fall "
    "silently to a default written for something else.",
    fix="decide each combination: `match (a, b):` with one `case` per combination is "
    "checked for a missing one (SUM005).",
    opt_in=True,
)
CAS003: Final = RuleMeta(
    id="CAS003",
    title="Ranges leave no gaps",
    zones=ALL_ZONES,
    level=Level.SYNTAX,
    why="thresholds that leave a value between them out are an off-by-one: that value "
    "reaches none of the branches written for its neighbours.",
    fix="make one comparison inclusive (`<=` or `>=`), or add a branch for the gap.",
    opt_in=True,
)

CAS004: Final = RuleMeta(
    id="CAS004",
    title="Every value a field is given has a branch",
    zones=ALL_ZONES,
    level=Level.TYPED,
    in_tests=False,
    why="the project sets a value that this dispatch doesn't handle: it falls to a default "
    "written for the others, or is silently ignored.",
    fix="add a branch for it; a `Literal` or `Enum` type on the field makes the type "
    "checker list every value (SUM006).",
    opt_in=True,
    whole_project=True,
)
CAS005: Final = RuleMeta(
    id="CAS005",
    title="Every value tested is one the field can hold",
    zones=ALL_ZONES,
    level=Level.TYPED,
    in_tests=False,
    why="the project never sets the value this branch tests for: usually a typo, or a "
    "state that was renamed or removed, so the branch never runs.",
    fix="test for a value the project sets, or remove the branch.",
    opt_in=True,
    whole_project=True,
)
CAS006: Final = RuleMeta(
    id="CAS006",
    title="Thresholds on one value agree",
    zones=ALL_ZONES,
    level=Level.TYPED,
    in_tests=False,
    why="two places split the same field one apart (`>= 400` here, `> 400` there): the "
    "value between them is in one group for one and in the other for the other, which is "
    "rarely meant.",
    fix="decide which group the boundary value belongs to, and write the split once, in a "
    "function both places call.",
    opt_in=True,
    whole_project=True,
)
DISPATCH: Final = 2
"""A decision dispatches on a field when it tests it against at least this many values."""
SHOWN_VALUES: Final = 6
PAIRED: Final = 2
"""A decision lists combinations when at least this many branches each test at least this
many of the same locations."""


type Readout = Callable[[Decision, FileContext], Diagnostics]
"""Reads findings off one decision."""
type TypedReadout = Callable[[Decision, FileContext, SemanticView], Diagnostics]
"""Reads findings off one decision, with the file's types."""

SCOPES: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Module)


def per_scope(meta: RuleMeta, readout: Readout) -> SyntaxRule:
    """A rule that reads every decision of each function and of the module's own code."""

    def check(node: ast.AST, ctx: FileContext) -> Diagnostics:
        assert isinstance(node, SCOPES)  # the engine gives it only these
        return tuple(d for decision in decisions(node, ctx) for d in readout(decision, ctx))

    return SyntaxRule(meta=meta, node_types=SCOPES, check=check)


def per_scope_typed(meta: RuleMeta, readout: TypedReadout) -> SyntaxRule:
    """`per_scope` for a rule that needs types: the engine runs it only when it has them."""

    def typed(decision: Decision, ctx: FileContext) -> Diagnostics:
        assert ctx.semantic is not None  # the engine runs typed rules only with types
        return readout(decision, ctx, ctx.semantic)

    return per_scope(meta, typed)


def scopes(tree: ast.Module) -> tuple[ast.Module | FunctionNode, ...]:
    """The module and every function in it: each makes its own decisions."""
    functions = (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef))
    return (tree, *functions)


def _dead_branches(decision: Decision, ctx: FileContext) -> Diagnostics:
    if decision.table.is_unreachable():
        return ()  # one report per dead region, not one per branch in it
    found: list[Diagnostic] = []
    for index, branch in enumerate(decision.branches):
        table = decision.table
        if _deliberate(branch.node, branch.body):
            continue
        if not table.allows(index):
            found.extend(_out_of_bounds(decision, index, ctx))
            continue
        if not table.is_dead(index):
            continue
        shown = _shown(branch.node)
        if decision.table.is_impossible(index):
            what = (
                f"`{shown}` is never true here: the code before it rules out every value it needs"
            )
        else:
            what = f"`{shown}` is never reached: earlier branches take every value it matches"
        found.append(_following_mypy(ctx.diagnostic(CAS001, branch.node, what), branch.body, ctx))
    return tuple(found)


def _following_mypy(
    diagnostic: Diagnostic, body: Sequence[ast.stmt], ctx: FileContext
) -> Diagnostic:
    """When the project turns on mypy's `warn_unreachable`, mypy reports the branch's
    first statement; this finding then gives way to it."""
    return dataclasses.replace(diagnostic, follows=unreachable_cause(ctx.span(body[0])))


def _out_of_bounds(decision: Decision, index: int, ctx: FileContext) -> Diagnostics:
    """A branch only a bound rules out: the types allow it, the bound doesn't."""
    unbounded = decision.unbounded
    if unbounded is None or not unbounded.allows(index):
        return ()  # the type itself rules it out: the type checker's business
    branch = decision.branches[index]
    reasons = [
        f"`{name}`: {decision.bounds[name]}"
        for name in locations(branch.when)
        if name in decision.bounds
    ]
    what = f"`{_shown(branch.node)}` is never true: " + "; ".join(reasons)
    return (ctx.diagnostic(CAS001, branch.node, what),)


def _deliberate(node: ast.AST, body: Sequence[ast.stmt]) -> bool:
    """A branch meant never to run: `if False:`, or one that only raises or asserts (a
    defensive check)."""
    if isinstance(node, ast.Constant):
        return True
    return all(_raises(stmt) for stmt in body)


def _raises(stmt: ast.stmt) -> bool:
    match stmt:
        case ast.Raise() | ast.Assert():
            return True
        case ast.Expr(
            value=ast.Call(func=ast.Name(id="assert_never") | ast.Attribute(attr="assert_never"))
        ):
            return True
        case _:
            return False


def _shown(node: ast.AST) -> str:
    text = ast.unparse(node)
    return text if len(text) <= 60 else f"{text[:57]}..."


def _unlisted_combinations(decision: Decision, ctx: FileContext) -> Diagnostics:
    if decision.subject is not None or not decision.path_complete:
        return ()
    if not isinstance(decision.node, ast.If) or not _lists_combinations(decision):
        return ()
    columns = decision.table.columns
    tested = decision.tested
    if not all(_is_finite(columns, location) for location in tested):
        return ()
    shown = dict.fromkeys(columns.describe(row, tested) for row in decision.table.to_default())
    where = _default_phrase(decision.default)
    return tuple(
        ctx.diagnostic(
            CAS002, decision.node, f"{state}: no branch takes it, so it {where}", distinct=state
        )
        for state in shown
    )


def _lists_combinations(decision: Decision) -> bool:
    """Two or more branches each name a combination (an `and` of tests) of the same two
    or more locations. An `or` names no combination, and a decision with a dead branch is
    reported for that first."""
    table = decision.table
    if any(table.is_dead(i) for i in range(len(decision.branches))):
        return False
    tested = [frozenset(locations(b.when)) for b in decision.branches if is_combination(b.when)]
    pairs = {(a, b) for found in tested for a in found for b in found if a < b}
    return any(sum(1 for t in tested if {a, b} <= t) >= PAIRED for a, b in pairs)


def is_combination(formula: Formula) -> bool:
    """An `and` of tests, each of one location or its negation: one combination."""
    match formula:
        case Condition():
            return True
        case Not(item=item):
            return isinstance(item, Condition)
        case All(items=items):
            return all(is_combination(item) for item in items)
        case AnyOf():
            return False


def _is_finite(columns: Columns, location: str) -> bool:
    index = columns.locations.index(location)
    return all(isinstance(p, Point) for p in columns.partitions[index])


def _default_phrase(default: Default) -> str:
    match default.kind:
        case DefaultKind.RAISES:
            return "raises"
        case DefaultKind.RETURNS_NONE:
            return "returns None"
        case DefaultKind.NOTHING:
            return "is ignored" if not default.explicit else "reaches `pass`"
        case DefaultKind.CODE:
            first = ast.unparse(default.body[0]).splitlines()[0]
            return f"gets the default (`{first if len(first) <= 40 else first[:37] + '...'}`)"


def _gaps(decision: Decision, ctx: FileContext) -> Diagnostics:
    """Values between two thresholds that go to different branches, and reach neither.
    Only decisions made of thresholds count: `x != 1` or `if x:` leaves a value out on
    purpose."""
    table = decision.table
    columns = table.columns
    if len(columns.locations) != 1 or not decision.path_complete or decision.subject is not None:
        return ()
    tests = [c.test for b in decision.branches for c in conditions(b.when)]
    if not tests or not all(isinstance(t, Compare) for t in tests):
        return ()
    location, partitions = columns.locations[0], columns.partitions[0]
    reaching = frozenset(i for row in table.to_default() for i in row[0])
    line = [i for i, p in enumerate(partitions) if _is_number(p)]
    found: list[Diagnostic] = []
    for before, run, after in _runs(line, reaching):
        taken = _taken_by(table, before), _taken_by(table, after)
        if None in taken or taken[0] == taken[1]:
            continue
        if not _reported(run, partitions, reaching, decision.default):
            continue
        span = _interval(tuple(partitions[i] for i in run))
        where = _default_phrase(decision.default)
        what = f"`{location}` {span} reaches no branch, though values on both sides do: it {where}"
        found.append(ctx.diagnostic(CAS003, decision.node, what, distinct=span))
    return tuple(found)


def _taken_by(table: Table, partition: int) -> int | None:
    """The branch that takes a partition of a one-column table; None if the path rules it
    out or none does."""
    if any(partition in row[0] for row in table.excluded):
        return None
    return next(
        (i for i, rows in enumerate(table.branches) if any(partition in row[0] for row in rows)),
        None,
    )


def _is_number(partition: Partition) -> bool:
    return isinstance(partition, NumberRange) or (
        isinstance(partition, Point) and partition.value.number is not None
    )


def _runs(
    line: Sequence[int], reaching: frozenset[int]
) -> tuple[tuple[int, tuple[int, ...], int], ...]:
    """Runs of partitions that reach the default, each with the partition just before and
    just after it, which don't."""
    found: list[tuple[int, tuple[int, ...], int]] = []
    current: list[int] = []
    for position, index in enumerate(line):
        if index in reaching:
            current.append(index)
            continue
        start = position - len(current)
        if current and start > 0:
            found.append((line[start - 1], tuple(current), index))
        current = []
    return tuple(found)


def _reported(
    run: tuple[int, ...],
    partitions: Sequence[Partition],
    reaching: frozenset[int],
    default: Default,
) -> bool:
    """A single value left out is reported unless a default was written for it alone. A
    range is reported only when it fails: the default raises or returns None."""
    single = len(run) == 1 and isinstance(partitions[run[0]], Point)
    if single:
        return not (default.explicit and reaching == frozenset(run))
    return default.kind in {DefaultKind.RAISES, DefaultKind.RETURNS_NONE}


def _interval(parts: Sequence[Partition]) -> str:
    match parts:
        case [Point() as only]:
            return f"= {only}"
        case _:
            return f"in {_left(parts[0])}, {_right(parts[-1])}"


def _left(partition: Partition) -> str:
    match partition:
        case Point():
            return f"[{partition}"
        case NumberRange() | Other():
            return str(partition).split(",", 1)[0]


def _right(partition: Partition) -> str:
    match partition:
        case Point():
            return f"{partition}]"
        case NumberRange() | Other():
            return str(partition).rsplit(", ", 1)[-1]


def _unhandled_values(decision: Decision, ctx: FileContext, view: SemanticView) -> Diagnostics:
    """A value the project writes into a field that a dispatch on it leaves to a default
    that doesn't use it."""
    if not decision.path_complete or len(decision.tested) != 1:
        return ()
    location = decision.tested[0]
    field = decision.fields.get(location)
    values = None if field is None else view.field_values.get(field)
    if values is None or _dispatching_branches(decision, location) < DISPATCH:
        return ()
    default = decision.default
    if default.kind is DefaultKind.CODE and _reads(default.body, location):
        return ()  # the default uses the value: open by design
    columns = decision.table.columns
    column = columns.locations.index(location)
    reaching = sorted({i for row in decision.table.to_default() for i in row[column]})
    found: list[Diagnostic] = []
    for index in reaching:
        partition = columns.partitions[column][index]
        assert isinstance(partition, Point)  # decisions give only closed fields
        where = values.first_set.get(partition.value)
        verb = "passed" if "(" in (field or "") else "set"
        at = "" if where is None else f", {verb} at {where.path}:{where.line},"
        what = (
            f"`{location}` can be {partition.value}{at} but no branch handles it: it "
            f"{_default_phrase(default)}"
        )
        found.append(
            ctx.diagnostic(
                CAS004,
                decision.node,
                what,
                distinct=str(partition.value),
                related=() if where is None else (where,),
            )
        )
    return tuple(found)


def _dispatching_branches(decision: Decision, location: str) -> int:
    """How many branches test the location for a value: a dispatch has two or more. One
    branch (`if x not in VALID: raise`) is a check, and its default is the normal path."""
    return sum(1 for b in decision.branches if _names_value(b.when, location, positive=True))


def _names_value(formula: Formula, location: str, *, positive: bool) -> bool:
    """Whether the formula picks values of the location by name: `x == "a"`, `x in ("a",
    "b")`, under `and` and `or`."""
    match formula:
        case Condition(location=found, test=Eq()):
            return found == location and positive
        case Condition():
            return False
        case Not(item=item):
            return _names_value(item, location, positive=not positive)
        case All(items=items) | AnyOf(items=items):
            return any(_names_value(item, location, positive=positive) for item in items)


def _reads(body: Sequence[ast.stmt], location: str) -> bool:
    """The code reads the location, or passes on the object holding it."""
    root = location.split(".", 1)[0]
    return any(
        isinstance(node, ast.Name) and node.id == root for stmt in body for node in ast.walk(stmt)
    )


def _never_set(node: ast.AST, ctx: FileContext) -> Diagnostics:
    """A test of a field for a value the project never writes into it. Each comparison is
    read on its own, so the rest of its condition needn't be readable."""
    view = ctx.semantic
    assert view is not None  # the engine runs typed rules only with types
    found: list[Diagnostic] = []
    for field_expr, literal, where in _value_tests(node):
        field = field_of(field_expr, view)
        values = None if field is None else view.field_values.get(field)
        if values is None or not values.domain.is_closed or not values.set_by_code:
            continue
        if literal in values.domain.values:
            continue
        known = sorted(str(v) for v in values.domain.values)
        shown = ", ".join(known[:SHOWN_VALUES]) + (", ..." if len(known) > SHOWN_VALUES else "")
        what = (
            f"`{ast.unparse(field_expr)}` is never {literal}: the project sets it only to {shown}"
        )
        found.append(ctx.diagnostic(CAS005, where, what, distinct=str(literal)))
    return tuple(found)


def _value_tests(node: ast.AST) -> Iterator[tuple[ast.expr, Value, ast.AST]]:
    """(the attribute tested, a literal it is tested for, where) for `x.f == "a"`,
    `"a" != x.f`, `x.f in ("a", "b")` and `match x.f: case "a"`."""
    match node:
        case ast.Compare(left=left, ops=[ast.Eq() | ast.NotEq()], comparators=[right]):
            pairs = ((left, right), (right, left))
            yield from (
                (field, literal, node)
                for field, other in pairs
                if isinstance(field, ast.Attribute)
                and (literal := literal_value(other)) is not None
            )
        case ast.Compare(
            left=ast.Attribute() as field,
            ops=[ast.In() | ast.NotIn()],
            comparators=[ast.Tuple(elts=items) | ast.List(elts=items) | ast.Set(elts=items)],
        ):
            yield from (
                (field, literal, node)
                for item in items
                if (literal := literal_value(item)) is not None
            )
        case ast.Match(subject=ast.Attribute() as field, cases=cases):
            yield from (
                (field, literal, case.pattern)
                for case in cases
                for pattern in _alternatives(case.pattern)
                if (literal := literal_value(pattern.value)) is not None
            )
        case _:
            return


def _alternatives(pattern: ast.pattern) -> Iterator[ast.MatchValue]:
    match pattern:
        case ast.MatchValue():
            yield pattern
        case ast.MatchOr(patterns=options):
            yield from (p for option in options for p in _alternatives(option))
        case _:
            return


def threshold_sites(ctx: FileContext, view: SemanticView) -> Iterator[tuple[str, Threshold]]:
    """Each comparison of an `int` field with a constant in the file's decisions."""
    for scope in scopes(ctx.tree):
        for decision in decisions(scope, ctx):
            for branch in decision.branches:
                yield from _thresholds(branch.node, ctx, view)


def _thresholds(
    test: ast.AST, ctx: FileContext, view: SemanticView
) -> Iterator[tuple[str, Threshold]]:
    for node in ast.walk(test):
        match node:
            case ast.Compare(left=ast.Attribute() as left, ops=[op], comparators=[right]):
                field = field_of(left, view)
                bound = literal_value(right)
                number = None if bound is None else bound.number
                symbol = COMPARISONS.get(type(op))
                if field is None or number is None or symbol is None:
                    continue
                cut = cut_of(Compare(symbol, number))
                yield field, Threshold(cut, ast.unparse(node), ctx.span(node))
            case _:
                pass


def code_tests(ctx: FileContext) -> Iterator[tuple[str, int]]:
    """(field, value) for each decision that compares an `int` field with two or more
    integers: the integers may be codes."""
    for scope in scopes(ctx.tree):
        for decision in decisions(scope, ctx):
            for location, field in decision.fields.items():
                named = {
                    c.test.value.raw
                    for b in decision.branches
                    for c in conditions(b.when)
                    if c.location == location
                    and isinstance(c.test, Eq)
                    and isinstance(c.test.value.raw, int)
                    and not isinstance(c.test.value.raw, bool)
                }
                if len(named) >= DISPATCH:
                    yield from ((field, int(value)) for value in named)


def numeric_uses(ctx: FileContext, view: SemanticView) -> Iterator[str]:
    """Fields the file uses as numbers: in arithmetic, ordered, or as a count."""
    for node in ast.walk(ctx.tree):
        match node:
            case ast.BinOp(left=left, right=right):
                operands: tuple[ast.expr, ...] = (left, right)
            case ast.UnaryOp(operand=operand):
                operands = (operand,)
            case ast.AugAssign(target=target, value=value):
                operands = (target, value)
            case ast.Compare(left=left, ops=ops, comparators=rest) if any(
                type(op) in COMPARISONS for op in ops
            ):
                operands = (left, *rest)
            case ast.Call(func=ast.Name(id="range" | "sum" | "min" | "max"), args=args):
                operands = tuple(args)
            case ast.Subscript(slice=index):
                operands = (index,)
            case _:
                continue
        for operand in operands:
            field = field_of(operand, view)
            if field is not None:
                yield field


def _disagreeing_thresholds(
    decision: Decision, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    """A comparison of a field that cuts it one away from a comparison elsewhere."""
    found: list[Diagnostic] = []
    for branch in decision.branches:
        for field, here in _thresholds(branch.node, ctx, view):
            other = next(
                (
                    t
                    for t in view.thresholds.get(field, ())
                    if abs(t.cut - here.cut) == 1 and t.span != here.span
                ),
                None,
            )
            if other is None:
                continue
            owner, name = field.rsplit(".", 2)[-2:]
            what = (
                f"`{here.shown}` splits `{owner}.{name}` one away from `{other.shown}` at "
                f"{other.span.path}:{other.span.line}"
            )
            found.append(
                ctx.diagnostic(
                    CAS006, branch.node, what, distinct=here.shown, related=(other.span,)
                )
            )
    return tuple(found)


def missing_cases(decision: Decision) -> tuple[str, ...]:
    """For a `match` on a tuple of closed values with no `case _`: each combination no case
    takes, as a pattern (`(False, False)`)."""
    if decision.subject is None or decision.default.explicit or not decision.path_complete:
        return ()
    columns = decision.table.columns
    if not all(_is_finite(columns, location) for location in decision.subject):
        return ()
    return tuple(
        dict.fromkeys(
            _pattern(columns, row, decision.subject) for row in decision.table.to_default()
        )
    )


def _pattern(columns: Columns, row: Row, subject: Sequence[str]) -> str:
    items = []
    for location in subject:
        index = columns.locations.index(location)
        partitions, cell = columns.partitions[index], row[index]
        if len(cell) == len(partitions):
            items.append("_")
        else:
            items.append(" | ".join(str(partitions[i]) for i in sorted(cell)))
    return f"({', '.join(items)})"


def match_decisions(node: ast.Match, ctx: FileContext) -> tuple[Decision, ...]:
    """The decision a `match` statement makes, with the facts before it."""
    scope = ctx.enclosing_function(node) or ctx.tree
    return tuple(d for d in decisions(scope, ctx) if d.node is node)


RULES: Final = (
    per_scope(CAS001, _dead_branches),
    per_scope(CAS002, _unlisted_combinations),
    per_scope(CAS003, _gaps),
    per_scope_typed(CAS004, _unhandled_values),
    SyntaxRule(meta=CAS005, node_types=(ast.Compare, ast.Match), check=_never_set),
    per_scope_typed(CAS006, _disagreeing_thresholds),
)
