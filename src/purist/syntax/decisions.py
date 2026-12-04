"""Decisions: code that picks a branch from the values of locations. Core.

An `if`/`elif` chain, a run of `if c: <exit>`, and a `match` all become the same shape:
branches in order, each with a formula of conditions, and a default for what no branch
takes. Each decision carries its path condition: what the code before it has already
ruled out. A test purist can't read as a formula drops the decision; a path condition it
can't read is marked incomplete, and readouts that report something missing stay quiet.
"""

import ast
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from itertools import pairwise
from types import MappingProxyType
from typing import Final, final

from purist.semantic.coverage import (
    FALSE,
    FLIPPED,
    TRUE,
    All,
    AnyOf,
    Compare,
    Condition,
    Eq,
    Formula,
    Not,
    Op,
    Table,
    Truthy,
    build_table,
    locations,
)
from purist.semantic.domains import (
    BOOLS,
    FLOATS,
    INTS,
    NONE,
    Domain,
    EnumMember,
    Interval,
    Value,
    domain_of_type,
)
from purist.semantic.facts import Param, as_class_object
from purist.syntax.context import FileContext, FunctionNode
from purist.syntax.values import FIELD_TYPES, field_of, parameter

ASSERT_NEVER: Final = frozenset({"typing.assert_never", "typing_extensions.assert_never"})
EXITS: Final = (ast.Return, ast.Raise, ast.Continue, ast.Break)
COMPARISONS: Final[MappingProxyType[type[ast.cmpop], Op]] = MappingProxyType(
    {ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
)


class DefaultKind(Enum):
    """What happens to the states no branch takes."""

    RAISES = "raises"
    RETURNS_NONE = "returns None"
    NOTHING = "does nothing"
    CODE = "runs the default"


@final
@dataclass(frozen=True, slots=True)
class Branch:
    """One branch: its test as a formula, the node to report at, and its body."""

    when: Formula
    node: ast.AST
    body: tuple[ast.stmt, ...]


@final
@dataclass(frozen=True, slots=True)
class Default:
    """What no branch takes: an `else`, the code after a run of returning `if`s, a `case _`,
    or nothing at all."""

    kind: DefaultKind
    body: tuple[ast.stmt, ...]
    explicit: bool
    """Written for those states: an `else`, `case _`, or code after the run."""


@final
@dataclass(frozen=True, slots=True)
class Decision:
    """A decision, its table, and what readouts need to word a finding."""

    node: ast.If | ast.Match
    """The first statement: where a finding about the whole decision is reported."""
    branches: tuple[Branch, ...]
    default: Default
    table: Table
    domains: MappingProxyType[str, Domain]
    path_complete: bool
    """Every fact before the decision about its locations was read. When not, the table
    may let through states that can't arrive, so only dead branches can be trusted."""
    subject: tuple[str, ...] | None = None
    """For a `match` on a tuple, the location of each position."""
    fields: MappingProxyType[str, str] = MappingProxyType({})
    """Locations whose domain comes from the project's writes, with the field's full
    name: `order.status` is `app.Order.status`."""
    bounds: MappingProxyType[str, str] = MappingProxyType({})
    """Numbers with limits their type doesn't state, and why: `n` from `len(...)`."""
    unbounded: Table | None = None
    """The table without those limits, to tell a branch they rule out."""

    @property
    def tested(self) -> tuple[str, ...]:
        """The locations the branches test, in order (not those only the path mentions)."""
        return locations(AnyOf(tuple(b.when for b in self.branches)))


def decisions(scope: FunctionNode | ast.Module, ctx: FileContext) -> tuple[Decision, ...]:
    """The decisions in a function's own body (or a module's), not in nested functions."""
    func = scope if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef) else None
    reader = _reader(ctx, func)
    return tuple(reader.block(scope.body, (), function_body=func is not None))


@final
@dataclass(frozen=True, slots=True)
class _Fact:
    """A test known to hold (or, `positive` False, to fail) where a decision starts."""

    test: ast.expr
    positive: bool


@final
@dataclass(frozen=True, slots=True)
class _Read:
    formula: Formula
    occurrences: tuple[tuple[str, ast.expr], ...]
    """Each location, with the expression it was read from."""


@final
@dataclass(frozen=True, slots=True)
class _Reader:
    """Walks one function in order, tracking facts, and builds its decisions."""

    _ctx: FileContext
    _func: FunctionNode | None
    _params: MappingProxyType[str, Param]
    _annotations: MappingProxyType[str, ast.expr]

    def block(
        self,
        stmts: Sequence[ast.stmt],
        facts: tuple[_Fact, ...],
        *,
        function_body: bool = False,
        chained: bool = False,
    ) -> Iterator[Decision]:
        """Decisions in a block. `chained` for an `elif`: its decision is the chain's."""
        index = 0
        while index < len(stmts):
            stmt = stmts[index]
            run = () if chained and index == 0 else _run(stmts, index)
            if chained and index == 0:
                pass
            elif run:
                rest = tuple(stmts[index + len(run) :])
                yield from self._decision_of_run(run, rest, facts, function_body=function_body)
            elif isinstance(stmt, ast.If):
                yield from self._decision_of_chain(stmt, facts)
            elif isinstance(stmt, ast.Match):
                yield from self._decision_of_match(stmt, facts)
            for one in run or (stmt,):
                yield from self._inside(one, facts)
                after = _after(one, facts)
                if after is None:
                    return
                facts = after
            index += len(run) or 1

    def _inside(self, stmt: ast.stmt, facts: tuple[_Fact, ...]) -> Iterator[Decision]:
        """Decisions in the blocks a statement holds, with the facts that hold in each."""
        match stmt:
            case ast.If(test=test, body=body, orelse=orelse):
                yield from self.block(body, (*facts, _Fact(test, positive=True)))
                yield from self.block(orelse, (*facts, _Fact(test, positive=False)), chained=True)
            case ast.For() | ast.AsyncFor() | ast.While():
                kept = _kill(facts, stmt)
                yield from self.block(stmt.body, kept)
                yield from self.block(stmt.orelse, kept)
            case ast.With() | ast.AsyncWith():
                yield from self.block(stmt.body, _kill(facts, stmt))
            case ast.Try() | ast.TryStar():
                kept = _kill(facts, stmt)
                for part in (stmt.body, *(h.body for h in stmt.handlers), stmt.orelse):
                    yield from self.block(part, kept)
                yield from self.block(stmt.finalbody, kept)
            case ast.Match(cases=cases):
                kept = _kill(facts, stmt)
                for case in cases:
                    yield from self.block(case.body, kept)
            case _:
                pass

    def _decision_of_run(
        self,
        run: Sequence[ast.If],
        rest: tuple[ast.stmt, ...],
        facts: tuple[_Fact, ...],
        *,
        function_body: bool,
    ) -> Iterator[Decision]:
        tests = tuple((branch.test, tuple(branch.body)) for stmt in run for branch in _chain(stmt))
        default = _default_of(rest, explicit=bool(rest), function_body=function_body)
        found = self._build(run[0], tests, default, facts)
        if found is not None:
            yield found

    def _decision_of_chain(self, stmt: ast.If, facts: tuple[_Fact, ...]) -> Iterator[Decision]:
        links = _chain(stmt)
        tests = tuple((link.test, tuple(link.body)) for link in links)
        orelse = tuple(links[-1].orelse)
        default = _default_of(orelse, explicit=bool(orelse), function_body=False)
        found = self._build(stmt, tests, default, facts)
        if found is not None:
            yield found

    def _build(
        self,
        node: ast.If,
        tests: tuple[tuple[ast.expr, tuple[ast.stmt, ...]], ...],
        default: Default,
        facts: tuple[_Fact, ...],
    ) -> Decision | None:
        reads = tuple(self._read(test) for test, _ in tests)
        if any(r is None for r in reads):
            return None
        branches = tuple(
            Branch(r.formula, test, body)
            for r, (test, body) in zip(reads, tests, strict=True)
            if r is not None
        )
        occurrences = tuple(o for r in reads if r is not None for o in r.occurrences)
        return self._decide(node, branches, default, occurrences, facts, subject=None)

    def _decision_of_match(self, stmt: ast.Match, facts: tuple[_Fact, ...]) -> Iterator[Decision]:
        subject = _subject(stmt.subject)
        if subject is None:
            return
        cases = list(stmt.cases)
        default = Default(DefaultKind.NOTHING, (), explicit=False)
        last = cases[-1] if cases else None
        if last is not None and last.guard is None and _irrefutable(last.pattern):
            cases = cases[:-1]
            body = tuple(last.body)
            default = _default_of(body, explicit=True, function_body=False)
        branches: list[Branch] = []
        occurrences = [(key, expr) for key, expr in subject]
        keys = tuple(key for key, _ in subject)
        for case in cases:
            formula = self._pattern(case.pattern, keys)
            if formula is None:
                return
            if case.guard is not None:
                guard = self._read(case.guard)
                if guard is None:
                    return
                formula = All((formula, guard.formula))
                occurrences.extend(guard.occurrences)
            branches.append(Branch(formula, case.pattern, tuple(case.body)))
        found = self._decide(
            stmt,
            tuple(branches),
            default,
            tuple(occurrences),
            facts,
            subject=keys if len(keys) > 1 else None,
        )
        if found is not None:
            yield found

    def _decide(  # noqa: PLR0913
        self,
        node: ast.If | ast.Match,
        branches: tuple[Branch, ...],
        default: Default,
        occurrences: tuple[tuple[str, ast.expr], ...],
        facts: tuple[_Fact, ...],
        *,
        subject: tuple[str, ...] | None,
    ) -> Decision | None:
        own = frozenset(key for key, _ in occurrences)
        roots = frozenset(key.split(".", 1)[0] for key in own)
        path: list[Formula] = []
        complete = True
        before: list[tuple[str, ast.expr]] = []
        for fact in facts:
            read = self._read(fact.test)
            if read is None:
                complete = complete and not _mentions(fact.test, roots)
                continue
            if not own & frozenset(key for key, _ in read.occurrences):
                continue
            path.append(read.formula if fact.positive else Not(read.formula))
            before.extend(read.occurrences)
        domains: dict[str, Domain] = {}
        fields: dict[str, str] = {}
        bounded: dict[str, str] = {}
        loose: dict[str, Domain] = {}
        for key, expr in (*before, *occurrences):
            if key in domains:
                continue
            written = self._written(expr)
            if written is not None:
                fields[key], domains[key] = written
                continue
            found = self._domain(key, expr)
            if found is None:
                continue
            bound = None if found.numbers is None else self._bound(key, found.numbers.integral)
            if bound is not None and found.numbers is not None:
                limits, reason = bound
                bounded[key] = reason
                loose[key] = found
                found = Domain(found.values, _narrowed(found.numbers, limits), found.opened_by)
            domains[key] = found
        if not own <= domains.keys():
            return None
        usable = [f for f in path if frozenset(locations(f)) <= domains.keys()]
        complete = complete and len(usable) == len(path)
        formulas = tuple(b.when for b in branches)
        table = build_table(domains, All(tuple(usable)), formulas)
        if table is None:
            return None
        unbounded = (
            build_table({**domains, **loose}, All(tuple(usable)), formulas) if bounded else None
        )
        return Decision(
            node,
            branches,
            default,
            table,
            MappingProxyType(domains),
            complete,
            subject,
            MappingProxyType(fields),
            MappingProxyType(bounded),
            unbounded,
        )

    def _bound(self, key: str, integral: bool) -> tuple[Interval, str] | None:  # noqa: FBT001
        """Limits on a number the type doesn't state: a length, or `Annotated` bounds."""
        if key.startswith("len("):
            return NOT_NEGATIVE, "a length is never negative"
        annotation = self._annotations.get(key)
        if annotation is not None:
            limits = _annotated_bounds(annotation, self._ctx, integral=integral)
            if limits is not None:
                return limits, "its annotation bounds it"
        source = self._only_assignment(key)
        match source:
            case ast.Call(func=ast.Name(id="len" | "abs"), args=[_], keywords=[]):
                return NOT_NEGATIVE, f"`{ast.unparse(source)}` is never negative"
            case _:
                return None

    def _only_assignment(self, key: str) -> ast.expr | None:
        """The value of a local assigned exactly once in the function."""
        if self._func is None or "." in key:
            return None
        values = [
            node.value
            for node in ast.walk(self._func)
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name) and target.id == key
        ]
        stores = sum(
            1
            for node in ast.walk(self._func)
            if isinstance(node, ast.Name) and node.id == key and isinstance(node.ctx, ast.Store)
        )
        return values[0] if len(values) == 1 and stores == 1 else None

    def _written(self, expr: ast.expr) -> tuple[str, Domain] | None:
        """A `str` or `int` field, or a parameter, whose values the project's writes (or
        calls) list in full."""
        view = self._ctx.semantic
        field = None if view is None else field_of(expr, view) or self._parameter(expr)
        values = None if view is None or field is None else view.field_values.get(field)
        if field is None or values is None or not values.domain.is_closed:
            return None
        if not values.set_by_code:
            return None
        return (field, values.domain) if values.domain.values else None

    def _parameter(self, expr: ast.expr) -> str | None:
        """`app.render(fmt)` for `fmt` in `render`, a module-level function that never
        assigns it, if it is a `str` or an `int`: a closed type says its values itself."""
        func = self._func
        if func is None or not isinstance(expr, ast.Name) or expr.id not in self._annotations:
            return None
        param = self._params.get(expr.id)
        if param is None or param.type not in FIELD_TYPES:
            return None
        if self._ctx.parent(func) is not self._ctx.tree:
            return None
        assigned = any(
            isinstance(n, ast.Name) and n.id == expr.id and isinstance(n.ctx, ast.Store)
            for n in ast.walk(func)
        )
        return None if assigned else parameter(f"{self._ctx.module}.{func.name}", expr.id)

    def _domain(self, key: str, expr: ast.expr) -> Domain | None:
        if key.startswith("len("):
            return Domain(numbers=INTS)
        view = self._ctx.semantic
        if view is not None:
            found = view.type_of(expr)
            param = self._params.get(key)
            if found is None and param is not None:
                found = param.type
            return None if found is None else domain_of_type(found, view.judge)
        annotation = self._annotations.get(key)
        return None if annotation is None else _domain_of_annotation(annotation, self._ctx)

    def _read(self, test: ast.expr) -> _Read | None:
        """A test as a formula of conditions, or None if any part of it isn't one."""
        match test:
            case ast.BoolOp(op=op, values=values):
                parts = tuple(self._read(v) for v in values)
                if any(p is None for p in parts):
                    return None
                formulas = tuple(p.formula for p in parts if p is not None)
                occurrences = tuple(o for p in parts if p is not None for o in p.occurrences)
                joined = All(formulas) if isinstance(op, ast.And) else AnyOf(formulas)
                return _Read(joined, occurrences)
            case ast.UnaryOp(op=ast.Not(), operand=operand):
                inner = self._read(operand)
                return None if inner is None else _Read(Not(inner.formula), inner.occurrences)
            case ast.Compare(left=left, ops=ops, comparators=comparators):
                return self._compare(left, ops, comparators)
            case ast.Constant(value=bool() as value):
                return _Read(TRUE if value else FALSE, ())
            case _:
                key = location_key(test)
                if key is None:
                    return None
                return _Read(Condition(key, Truthy()), ((key, test),))

    def _compare(
        self, left: ast.expr, ops: Sequence[ast.cmpop], comparators: Sequence[ast.expr]
    ) -> _Read | None:
        operands = (left, *comparators)
        parts: list[Formula] = []
        occurrences: list[tuple[str, ast.expr]] = []
        for op, (a, b) in zip(ops, pairwise(operands), strict=True):
            one = self._compare_one(a, op, b)
            if one is None:
                return None
            parts.append(one.formula)
            occurrences.extend(one.occurrences)
        return _Read(parts[0] if len(parts) == 1 else All(tuple(parts)), tuple(occurrences))

    def _compare_one(self, left: ast.expr, op: ast.cmpop, right: ast.expr) -> _Read | None:
        key, value_side, flipped = location_key(left), right, False
        if key is None:
            key, value_side, flipped = location_key(right), left, True
        if key is None:
            return None
        subject = right if flipped else left
        formula = self._condition(key, op, value_side, flipped=flipped)
        return None if formula is None else _Read(formula, ((key, subject),))

    def _condition(
        self, key: str, op: ast.cmpop, side: ast.expr, *, flipped: bool
    ) -> Formula | None:
        match op:
            case ast.Eq() | ast.Is():
                value = self._value(side)
                return None if value is None else Condition(key, Eq(value))
            case ast.NotEq() | ast.IsNot():
                value = self._value(side)
                return None if value is None else Not(Condition(key, Eq(value)))
            case ast.In() | ast.NotIn() if not flipped:
                values = self._values(side)
                if values is None:
                    return None
                found = AnyOf(tuple(Condition(key, Eq(v)) for v in values))
                return found if isinstance(op, ast.In) else Not(found)
            case ast.Lt() | ast.LtE() | ast.Gt() | ast.GtE():
                value = self._value(side)
                number = None if value is None else value.number
                if number is None:
                    return None
                written = COMPARISONS[type(op)]
                return Condition(key, Compare(FLIPPED[written] if flipped else written, number))
            case _:
                return None

    def _values(self, side: ast.expr) -> tuple[Value, ...] | None:
        match side:
            case ast.Tuple(elts=elts) | ast.List(elts=elts) | ast.Set(elts=elts):
                values = tuple(self._value(e) for e in elts)
                return None if any(v is None for v in values) else tuple(v for v in values if v)
            case _:
                return None

    def _value(self, expr: ast.expr) -> Value | None:
        """A constant: a literal, a negative number, or an enum member."""
        match expr:
            case ast.Constant(value=float() as raw) if not math.isfinite(raw):
                return None
            case ast.Constant(value=bool() | int() | float() | str() | None as raw):
                return Value.of(raw)
            case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=int() | float() as raw)) if (
                not isinstance(raw, bool)
            ):
                return Value.of(-raw)
            case ast.Attribute(value=owner, attr=name):
                return self._constant(expr) or self._member(owner, name)
            case ast.Name():
                return self._constant(expr)
            case _:
                return None

    def _constant(self, expr: ast.Name | ast.Attribute) -> Value | None:
        """A module-level constant set to a literal: `STATE_DONE`."""
        view = self._ctx.semantic
        if view is None:
            return None
        name = self._ctx.qualified_name(expr)
        if name is None and isinstance(expr, ast.Name):
            name = f"{self._ctx.module}.{expr.id}"
        return None if name is None else view.constants.get(name)

    def _member(self, owner: ast.expr, name: str) -> Value | None:
        """`Status.OPEN`. mypy leaves code it finds unreachable without types, so the
        enum may have to be found by its name."""
        view = self._ctx.semantic
        if view is None:
            return None
        found = as_class_object(view.type_of(owner))
        enum = found.fullname if found is not None else self._ctx.qualified_name(owner)
        if enum is None and isinstance(owner, ast.Name):
            enum = f"{self._ctx.module}.{owner.id}"
        facts = None if enum is None else view.class_facts(enum)
        if enum is None or facts is None or not facts.is_enum:
            return None
        return Value.of(EnumMember(enum, name))

    def _pattern(self, pattern: ast.pattern, keys: tuple[str, ...]) -> Formula | None:
        """A case pattern over the subject's locations."""
        match pattern:
            case ast.MatchSequence(patterns=items) if len(keys) > 1:
                if len(items) != len(keys) or any(isinstance(i, ast.MatchStar) for i in items):
                    return None
                parts = tuple(
                    self._pattern(item, (key,)) for item, key in zip(items, keys, strict=True)
                )
                if any(p is None for p in parts):
                    return None
                return All(tuple(p for p in parts if p is not None))
            case ast.MatchOr(patterns=alternatives):
                parts = tuple(self._pattern(a, keys) for a in alternatives)
                if any(p is None for p in parts):
                    return None
                return AnyOf(tuple(p for p in parts if p is not None))
            case ast.MatchAs(pattern=None):
                return TRUE
            case ast.MatchAs(pattern=ast.pattern() as inner):
                return self._pattern(inner, keys)
            case ast.MatchValue(value=value) if len(keys) == 1:
                found = self._value(value)
                return None if found is None else Condition(keys[0], Eq(found))
            case ast.MatchSingleton(value=value) if len(keys) == 1:
                return Condition(keys[0], Eq(Value.of(value)))
            case _:
                return None


def _reader(ctx: FileContext, func: FunctionNode | None) -> _Reader:
    view = ctx.semantic
    signature = None if view is None or func is None else view.signature(func)
    params = {} if signature is None else {p.name: p for p in signature.params}
    annotations = MappingProxyType({}) if func is None else _annotations(func)
    return _Reader(ctx, func, MappingProxyType(params), annotations)


def location_key(expr: ast.expr) -> str | None:
    """A name for the place a value lives: `mode`, `self.status`, `order.kind.value`."""
    match expr:
        case ast.Name(id=name):
            return name
        case ast.Attribute(value=owner, attr=attr):
            base = location_key(owner)
            return None if base is None else f"{base}.{attr}"
        case ast.Call(func=ast.Name(id="len"), args=[arg], keywords=[]):
            base = location_key(arg)
            return None if base is None else f"len({base})"
        case _:
            return None


def _subject(expr: ast.expr) -> tuple[tuple[str, ast.expr], ...] | None:
    match expr:
        case ast.Tuple(elts=elts):
            keys = tuple(location_key(e) for e in elts)
            if any(k is None for k in keys) or len(set(keys)) != len(keys):
                return None
            return tuple((k, e) for k, e in zip(keys, elts, strict=True) if k is not None)
        case _:
            key = location_key(expr)
            return None if key is None else ((key, expr),)


def _irrefutable(pattern: ast.pattern) -> bool:
    match pattern:
        case ast.MatchAs(pattern=None):
            return True
        case ast.MatchAs(pattern=ast.pattern() as inner):
            return _irrefutable(inner)
        case ast.MatchOr(patterns=alternatives):
            return any(_irrefutable(a) for a in alternatives)
        case _:
            return False


def _chain(stmt: ast.If) -> tuple[ast.If, ...]:
    """The `if` and each `elif` after it."""
    links = [stmt]
    while len(links[-1].orelse) == 1 and isinstance(links[-1].orelse[0], ast.If):
        links.append(links[-1].orelse[0])
    return tuple(links)


def exits(body: Sequence[ast.stmt]) -> bool:
    """A block that never falls through to the code after it."""
    if not body:
        return False
    last = body[-1]
    match last:
        case ast.Return() | ast.Raise() | ast.Continue() | ast.Break():
            return True
        case ast.If(body=inner, orelse=orelse):
            return exits(inner) and exits(orelse)
        case ast.Assert(test=ast.Constant(value=False)):
            return True
        case ast.Expr(value=ast.Call(func=ast.Name(id="assert_never"))):
            return True
        case _:
            return False


def _run(stmts: Sequence[ast.stmt], index: int) -> tuple[ast.If, ...]:
    """The run of `if c: <exit>` statements starting at `index`, if it starts there: each
    branch exits and none has an `else`, so the code after the run is their default."""
    if index > 0 and _guard(stmts[index - 1]):
        return ()
    found: list[ast.If] = []
    for stmt in stmts[index:]:
        if not _guard(stmt):
            break
        assert isinstance(stmt, ast.If)  # checked by _guard
        found.append(stmt)
    return tuple(found)


def _guard(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If):
        return False
    links = _chain(stmt)
    return not links[-1].orelse and all(exits(link.body) for link in links)


def _default_of(body: tuple[ast.stmt, ...], *, explicit: bool, function_body: bool) -> Default:
    match body:
        case ():
            kind = DefaultKind.RETURNS_NONE if function_body else DefaultKind.NOTHING
        case (ast.Raise() | ast.Assert(test=ast.Constant(value=False)), *_):
            kind = DefaultKind.RAISES
        case (ast.Expr(value=ast.Call(func=ast.Name(id="assert_never"))), *_):
            kind = DefaultKind.RAISES
        case (ast.Return(value=None | ast.Constant(value=None)), *_):
            kind = DefaultKind.RETURNS_NONE
        case (ast.Pass(),):
            kind = DefaultKind.NOTHING
        case _:
            kind = DefaultKind.CODE
    return Default(kind, body, explicit)


def _after(stmt: ast.stmt, facts: tuple[_Fact, ...]) -> tuple[_Fact, ...] | None:
    """The facts that hold after a statement; None if code after it never runs."""
    kept = _kill(facts, stmt)
    match stmt:
        case ast.If(test=test, body=body, orelse=orelse):
            body_exits, else_exits = exits(body), exits(orelse)
            if body_exits and else_exits:
                return None
            if body_exits:
                negated = (*kept, _Fact(test, positive=False))
                match orelse:
                    case [ast.If() as chained]:  # an `elif`: its own facts hold too
                        return _after(chained, negated)
                    case _:
                        return negated
            if else_exits:
                return (*kept, _Fact(test, positive=True))
            return kept
        case ast.Assert(test=test):
            return (*kept, _Fact(test, positive=True))
        case ast.Return() | ast.Raise() | ast.Continue() | ast.Break():
            return None
        case _:
            return kept


def _kill(facts: tuple[_Fact, ...], stmt: ast.stmt) -> tuple[_Fact, ...]:
    """Facts that still hold once `stmt` has run: none about a name it assigns, and none
    about an attribute if it calls anything or assigns one."""
    assigned: set[str] = set()
    touches_attributes = False
    for node in ast.walk(stmt):
        match node:
            case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
                assigned.add(name)
            case ast.Attribute(ctx=ast.Store() | ast.Del()) | ast.Call():
                touches_attributes = True
            case _:
                pass
    return tuple(
        fact
        for fact in facts
        if not _mentions(fact.test, frozenset(assigned))
        and not (touches_attributes and _reads_attribute(fact.test))
    )


def _mentions(expr: ast.expr, names: frozenset[str]) -> bool:
    return any(isinstance(n, ast.Name) and n.id in names for n in ast.walk(expr))


def _reads_attribute(expr: ast.expr) -> bool:
    """Reads state a call may change: an attribute, or a length."""
    return any(isinstance(n, ast.Attribute | ast.Call) for n in ast.walk(expr))


def _annotations(func: FunctionNode) -> MappingProxyType[str, ast.expr]:
    args = func.args
    every = (*args.posonlyargs, *args.args, *args.kwonlyargs)
    return MappingProxyType({a.arg: a.annotation for a in every if a.annotation is not None})


NOT_NEGATIVE: Final = Interval(0, None, integral=False)
BOUNDS: Final = MappingProxyType(
    {"Ge": ("low", 0), "Gt": ("low", 1), "Le": ("high", 0), "Lt": ("high", -1)}
)
"""annotated_types' bounds: which end each sets, and the step past a strict bound on an
`int` (a strict bound on a `float` is taken as inclusive, which only widens it)."""
FIELD_BOUNDS: Final = MappingProxyType({"ge": "Ge", "gt": "Gt", "le": "Le", "lt": "Lt"})


def _narrowed(numbers: Interval, limits: Interval) -> Interval:
    low = (
        limits.low
        if numbers.low is None
        else numbers.low
        if limits.low is None
        else max(numbers.low, limits.low)
    )
    high = (
        limits.high
        if numbers.high is None
        else numbers.high
        if limits.high is None
        else min(numbers.high, limits.high)
    )
    return Interval(low, high, numbers.integral)


def _annotated_bounds(annotation: ast.expr, ctx: FileContext, *, integral: bool) -> Interval | None:
    """`Annotated[int, Ge(0), Le(100)]`, with annotated_types or pydantic's `Field`."""
    match annotation:
        case ast.Subscript(value=head, slice=ast.Tuple(elts=[_, *metadata])) if ctx.qualified_name(
            head
        ) in {"typing.Annotated", "typing_extensions.Annotated"}:
            pass
        case _:
            return None
    low: float | None = None
    high: float | None = None
    for item in metadata:
        for kind, bound in _bounds_of(item, ctx):
            end, step = BOUNDS[kind]
            step = step if integral else 0
            if end == "low":
                low = bound + step if low is None else max(low, bound + step)
            else:
                high = bound + step if high is None else min(high, bound + step)
    return None if low is None and high is None else Interval(low, high, integral=False)


def _bounds_of(item: ast.expr, ctx: FileContext) -> Iterator[tuple[str, float]]:
    if not isinstance(item, ast.Call):
        return
    name = (ctx.qualified_name(item.func) or "").rsplit(".", 1)[-1]
    if name in BOUNDS and len(item.args) == 1:
        number = _number(item.args[0])
        if number is not None:
            yield name, number
    if name in {"Field", "Interval"}:
        for keyword in item.keywords:
            kind = FIELD_BOUNDS.get(keyword.arg or "")
            number = _number(keyword.value)
            if kind is not None and number is not None:
                yield kind, number


def _number(expr: ast.expr) -> float | None:
    match expr:
        case ast.Constant(value=int() | float() as raw) if not isinstance(raw, bool):
            return float(raw)
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=int() | float() as raw)) if (
            not isinstance(raw, bool)
        ):
            return -float(raw)
        case _:
            return None


def _domain_of_annotation(annotation: ast.expr, ctx: FileContext) -> Domain | None:
    """The domain of an annotation read from the syntax alone (`--fast`): `bool`, `int`,
    `float`, `str`, `Literal[...]`, and those with `| None` or `Optional`."""
    match annotation:
        case ast.Name(id="bool"):
            return BOOLS
        case ast.Name(id="int"):
            return Domain(numbers=INTS)
        case ast.Name(id="float"):
            return Domain(numbers=FLOATS)
        case ast.Name(id="str"):
            return Domain(opened_by=("`str`",))
        case ast.Constant(value=None):
            return NONE
        case ast.BinOp(left=left, op=ast.BitOr(), right=right):
            a, b = _domain_of_annotation(left, ctx), _domain_of_annotation(right, ctx)
            return None if a is None or b is None else a.join(b)
        case ast.Subscript(value=head, slice=inner):
            name = ctx.qualified_name(head)
            if name in {"typing.Optional", "typing_extensions.Optional"}:
                found = _domain_of_annotation(inner, ctx)
                return None if found is None else found.join(NONE)
            if name in {"typing.Literal", "typing_extensions.Literal"}:
                items = inner.elts if isinstance(inner, ast.Tuple) else [inner]
                values = tuple(
                    Value.of(i.value)
                    for i in items
                    if isinstance(i, ast.Constant) and isinstance(i.value, bool | int | str)
                )
                return Domain(frozenset(values)) if len(values) == len(items) else None
            return None
        case _:
            return None
