"""Decision tables: which states reach which branch. Core.

A decision's branches are formulas of conditions on locations. Each location's domain is
cut into partitions (equivalence classes) that every condition in the decision treats
alike, so the table is exact. The table is never listed out: Maranget's usefulness check
("Warnings for pattern matching", JFP 2007), which OCaml and Rust use for `match`, splits
one column at a time, only along partitions some row tells apart, and returns witnesses:
compact descriptions of the states that reach a row.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from types import MappingProxyType
from typing import Final, Literal, final, override

from purist.model.diagnostics import Span
from purist.semantic.domains import Domain, EnumMember, Interval, Value

MAX_ROWS: Final = 256
"""More rows than this in a formula's normal form and purist stops: a limit on the size of
the code written, not on the product of the domains."""
MAX_PARTITIONS: Final = 64

type Op = Literal["<", "<=", ">", ">="]
FLIPPED: Final[MappingProxyType[Op, Op]] = MappingProxyType(
    {"<": ">", "<=": ">=", ">": "<", ">=": "<="}
)


@final
@dataclass(frozen=True, slots=True)
class Eq:
    """`x == value`, `x is value`."""

    value: Value


@final
@dataclass(frozen=True, slots=True)
class Compare:
    """`x < bound` and the like."""

    op: Op
    bound: float


@final
@dataclass(frozen=True, slots=True)
class Truthy:
    """`if x:`."""


type Test = Eq | Compare | Truthy


@final
@dataclass(frozen=True, slots=True)
class Condition:
    """One test on one location: an atomic predicate."""

    location: str
    test: Test


@final
@dataclass(frozen=True, slots=True)
class All:
    """`and`; with no items, true."""

    items: tuple[Formula, ...]


@final
@dataclass(frozen=True, slots=True)
class AnyOf:
    """`or`; with no items, false."""

    items: tuple[Formula, ...]


@final
@dataclass(frozen=True, slots=True)
class Not:
    item: Formula


type Formula = Condition | All | AnyOf | Not
TRUE: Final = All(())
FALSE: Final = AnyOf(())


def conditions(formula: Formula) -> Iterator[Condition]:
    """Every condition in a formula."""
    match formula:
        case Condition():
            yield formula
        case All(items=items) | AnyOf(items=items):
            for item in items:
                yield from conditions(item)
        case Not(item=item):
            yield from conditions(item)


def locations(formula: Formula) -> tuple[str, ...]:
    """The locations a formula tests, in order of first appearance."""
    return tuple(dict.fromkeys(c.location for c in conditions(formula)))


@final
@dataclass(frozen=True, slots=True)
class Point:
    """One value."""

    value: Value

    @override
    def __str__(self) -> str:
        return str(self.value)


@final
@dataclass(frozen=True, slots=True)
class NumberRange:
    """Numbers between two cuts; None is unbounded."""

    low: float | None
    high: float | None
    low_closed: bool
    high_closed: bool

    @property
    def sample(self) -> float:
        """A number inside the range: every condition answers the same for all of them."""
        if self.low is None:
            return 0.0 if self.high is None else self.high - 1
        return self.low + 1 if self.high is None else (self.low + self.high) / 2

    @override
    def __str__(self) -> str:
        left = "(-∞" if self.low is None else f"{'[' if self.low_closed else '('}{_num(self.low)}"
        right = (
            "∞)" if self.high is None else f"{_num(self.high)}{']' if self.high_closed else ')'}"
        )
        return f"{left}, {right}"


@final
@dataclass(frozen=True, slots=True)
class Other:
    """Values the decision doesn't name, from an open domain."""

    @override
    def __str__(self) -> str:
        return "other values"


type Partition = Point | NumberRange | Other


def _num(number: float) -> str:
    return str(int(number)) if float(number).is_integer() else str(number)


def holds(test: Test, partition: Partition) -> bool:
    """Whether a test is true for the values in a partition (the same for all of them)."""
    match partition:
        case Point(value=point):
            return _holds_at(test, point)
        case NumberRange():
            return _holds_on_range(test, partition.sample)
        case Other():
            return isinstance(test, Truthy)


def _holds_at(test: Test, point: Value) -> bool:
    match test:
        case Eq(value=value):
            return _equal(value, point)
        case Compare(op=op, bound=bound):
            number = point.number
            return number is not None and _compare(number, op, bound)
        case Truthy():
            return point.truthy


def _holds_on_range(test: Test, sample: float) -> bool:
    match test:
        case Eq():
            return False  # every value a test names is a point of its own
        case Compare(op=op, bound=bound):
            return _compare(sample, op, bound)
        case Truthy():
            return sample != 0


def _equal(left: Value, right: Value) -> bool:
    if left == right:
        return True
    a, b = left.number, right.number
    return a is not None and b is not None and a == b


def _compare(number: float, op: Op, bound: float) -> bool:
    match op:
        case "<":
            return number < bound
        case "<=":
            return number <= bound
        case ">":
            return number > bound
        case ">=":
            return number >= bound


def partitions(domain: Domain, tests: Iterable[Test]) -> tuple[Partition, ...] | None:
    """The domain cut by the tests: each value is a partition, numbers are split at every
    bound a test mentions (Rust's range splitting), and an open domain has one partition
    for the values no test names. None if there are too many."""
    tests = tuple(tests)
    named = tuple(t.value for t in tests if isinstance(t, Eq))
    found: list[Partition] = [
        Point(v) for v in sorted(domain.values, key=_order) if v.number is None
    ]
    if domain.opened_by:
        extra = [v for v in named if v.number is None and v not in domain.values]
        if any(isinstance(t, Truthy) for t in tests):
            extra.append(Value.of(""))
        found.extend(Point(v) for v in dict.fromkeys(extra) if v not in domain.values)
    cuts = [v.number for v in domain.values if v.number is not None]
    if domain.numbers is not None:
        cuts.extend(v.number for v in named if v.number is not None)
        cuts.extend(t.bound for t in tests if isinstance(t, Compare))
        if any(isinstance(t, Truthy) for t in tests):
            cuts.append(0.0)
        found.extend(_number_line(domain.numbers, cuts))
    else:
        found.extend(Point(Value.of(_as_number(n))) for n in sorted(set(cuts)))
    if domain.opened_by:
        found.append(Other())
    return tuple(found) if len(found) <= MAX_PARTITIONS else None


def _as_number(number: float | None) -> int | float:
    assert number is not None  # filtered by the caller
    return int(number) if float(number).is_integer() else number


def _order(value: Value) -> tuple[str, str]:
    return (value.kind, str(value.raw))


def _number_line(bounds: Interval, cuts: Iterable[float | None]) -> Iterator[Partition]:
    """Points at each cut a number can take, and the ranges between them."""
    low, high = bounds.low, bounds.high
    values = {c for c in cuts if c is not None}
    inside = sorted(c for c in values if (low is None or c > low) and (high is None or c < high))
    low_point = low is not None and low in values
    high_point = high is not None and high in values and high != low
    if low_point:
        yield Point(Value.of(_as_number(low)))
    edges: list[float | None] = [low, *inside, high]
    for index, (start, end) in enumerate(pairwise(edges)):
        yield from _range(
            start,
            end,
            low_closed=index == 0 and start is not None and not low_point,
            high_closed=index == len(edges) - 2 and end is not None and not high_point,
            integral=bounds.integral,
        )
        if index < len(inside) and (not bounds.integral or float(inside[index]).is_integer()):
            yield Point(Value.of(_as_number(inside[index])))
    if high_point:
        yield Point(Value.of(_as_number(high)))


def _range(
    low: float | None,
    high: float | None,
    *,
    low_closed: bool,
    high_closed: bool,
    integral: bool,
) -> Iterator[Partition]:
    if low is not None and high is not None and low == high:
        if low_closed and high_closed:
            yield Point(Value.of(_as_number(low)))
        return
    if not integral:
        yield NumberRange(low, high, low_closed, high_closed)
        return
    first = None if low is None else _first_int(low, closed=low_closed)
    last = None if high is None else _last_int(high, closed=high_closed)
    if first is not None and last is not None:
        if first > last:
            return
        if first == last:
            yield Point(Value.of(first))
            return
    yield NumberRange(low, high, low_closed, high_closed)


def _first_int(low: float, *, closed: bool) -> int:
    whole = int(low // 1)
    return whole if closed and whole == low else whole + 1


def _last_int(high: float, *, closed: bool) -> int:
    whole = int(-(-high // 1))
    return whole if closed and whole == high else whole - 1


type Cell = frozenset[int]
type Row = tuple[Cell, ...]


@final
@dataclass(frozen=True, slots=True)
class Columns:
    """The locations a decision reads, each with its partitions."""

    locations: tuple[str, ...]
    partitions: tuple[tuple[Partition, ...], ...]

    def full(self) -> Row:
        return tuple(frozenset(range(len(p))) for p in self.partitions)

    def describe(self, row: Row, shown: Sequence[str] | None = None) -> str:
        """`a=True, b=False`; a column any value reaches is left out."""
        parts = []
        for location, partitions, cell in zip(self.locations, self.partitions, row, strict=True):
            if shown is not None and location not in shown:
                continue
            if len(cell) == len(partitions):
                continue
            values = " | ".join(str(partitions[i]) for i in sorted(cell))
            parts.append(f"{location}={values}")
        return ", ".join(parts) if parts else "every value"


def rows_of(formula: Formula, columns: Columns, *, positive: bool = True) -> tuple[Row, ...] | None:
    """The formula in disjunctive normal form, as rows of the pattern matrix; None if that
    is too big."""
    match formula:
        case Condition(location=location, test=test):
            column = columns.locations.index(location)
            partitions = columns.partitions[column]
            cell = frozenset(i for i, p in enumerate(partitions) if holds(test, p) == positive)
            if not cell:
                return ()
            full = columns.full()
            return (tuple(cell if i == column else c for i, c in enumerate(full)),)
        case Not(item=item):
            return rows_of(item, columns, positive=not positive)
        case All(items=items):
            combine = _conjunction if positive else _disjunction
            return combine(items, columns, positive=positive)
        case AnyOf(items=items):
            combine = _disjunction if positive else _conjunction
            return combine(items, columns, positive=positive)


def _disjunction(
    items: tuple[Formula, ...], columns: Columns, *, positive: bool
) -> tuple[Row, ...] | None:
    found: list[Row] = []
    for item in items:
        rows = rows_of(item, columns, positive=positive)
        if rows is None:
            return None
        found.extend(rows)
    return tuple(found) if len(found) <= MAX_ROWS else None


def _conjunction(
    items: tuple[Formula, ...], columns: Columns, *, positive: bool
) -> tuple[Row, ...] | None:
    current: tuple[Row, ...] = (columns.full(),)
    for item in items:
        rows = rows_of(item, columns, positive=positive)
        if rows is None:
            return None
        combined = tuple(
            meet
            for left in current
            for right in rows
            if (meet := tuple(a & b for a, b in zip(left, right, strict=True))) and all(meet)
        )
        if len(combined) > MAX_ROWS:
            return None
        current = combined
    return current


def witnesses(matrix: Sequence[Row], query: Row) -> tuple[Row, ...]:
    """The states in `query` that no row of `matrix` covers, as disjoint rows: empty when
    the query is not useful. One column at a time, split only where some row tells the
    partitions apart."""
    if not query:
        return () if matrix else ((),)
    first, rest = query[0], query[1:]
    found: list[Row] = []
    for block in _blocks(first, [row[0] for row in matrix]):
        below = [row[1:] for row in matrix if block <= row[0]]
        found.extend((block, *w) for w in witnesses(below, rest))
    return tuple(found)


def _blocks(cell: Cell, row_cells: Sequence[Cell]) -> tuple[Cell, ...]:
    """`cell` split into the groups of partitions that every row treats alike."""
    groups: dict[tuple[bool, ...], set[int]] = {}
    for index in sorted(cell):
        groups.setdefault(tuple(index in c for c in row_cells), set()).add(index)
    return tuple(frozenset(g) for g in groups.values())


def merged(rows: Iterable[Row]) -> tuple[Row, ...]:
    """Rows that differ in one column joined into one, until none do: the shortest way to
    say the same states."""
    current = list(dict.fromkeys(rows))
    changed = True
    while changed:
        changed = False
        pairs = ((a, b) for a in range(len(current)) for b in range(a + 1, len(current)))
        for first, second in pairs:
            joined = _join(current[first], current[second])
            if joined is not None:
                current = [r for k, r in enumerate(current) if k not in (first, second)] + [joined]
                changed = True
                break
    return tuple(sorted(current, key=lambda r: tuple(tuple(sorted(c)) for c in r)))


def _join(left: Row, right: Row) -> Row | None:
    differ = [i for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
    if len(differ) != 1:
        return None
    column = differ[0]
    return tuple(
        a | b if i == column else a for i, (a, b) in enumerate(zip(left, right, strict=True))
    )


@final
@dataclass(frozen=True, slots=True)
class Threshold:
    """Where a comparison of an integer splits it: `x >= 400` and `x > 399` both cut
    between 399 and 400, at 399.5."""

    cut: float
    shown: str
    """The comparison as written."""
    span: Span


def cut_of(test: Compare) -> float:
    """The point between two integers where a comparison changes its answer."""
    match test.op:
        case "<" | ">=":
            return math.ceil(test.bound) - 0.5
        case "<=" | ">":
            return math.floor(test.bound) + 0.5


@final
@dataclass(frozen=True, slots=True)
class Table:
    """A decision as a pattern matrix: rows the path condition rules out, then each
    branch's rows in order."""

    columns: Columns
    excluded: tuple[Row, ...]
    branches: tuple[tuple[Row, ...], ...]

    def is_dead(self, index: int) -> bool:
        """No state reaches branch `index`: earlier branches or the path take them all."""
        before = [*self.excluded, *(r for b in self.branches[:index] for r in b)]
        return not any(witnesses(before, row) for row in self.branches[index])

    def is_unreachable(self) -> bool:
        """The path rules out every state: the whole decision is dead code, and the
        decision that made it so is where to look."""
        return not witnesses(self.excluded, self.columns.full())

    def is_impossible(self, index: int) -> bool:
        """Branch `index` can't be true at all here, whatever came before in the decision."""
        return not any(witnesses(self.excluded, row) for row in self.branches[index])

    def allows(self, index: int) -> bool:
        """The domains alone allow branch `index`: some value of each location makes its
        test true. When they don't, the types rule it out, which is the type checker's
        business (mypy's `warn_unreachable`), and often a check meant for untyped
        callers."""
        return bool(self.branches[index])

    def to_default(self) -> tuple[Row, ...]:
        """The states no branch takes, merged."""
        every = [*self.excluded, *(r for b in self.branches for r in b)]
        return merged(witnesses(every, self.columns.full()))


def named_value(test: Test) -> Value | None:
    """The value an equality test names; None for a comparison or a truth test."""
    match test:
        case Eq(value=value):
            return value
        case Compare() | Truthy():
            return None


def _comparable(domain: Domain, tests: Sequence[Test]) -> bool:
    """Whether every value the tests name is the kind the domain holds. An `IntEnum` or
    `StrEnum` member equals a plain number or string, so a test that mixes the two can't
    be decided by value."""
    enums = {v.raw.enum for v in domain.values if isinstance(v.raw, EnumMember)}
    for test in tests:
        named = named_value(test)
        if named is None or named.raw is None:
            continue
        raw = named.raw
        if isinstance(raw, EnumMember) != bool(enums) or (
            isinstance(raw, EnumMember) and raw.enum not in enums
        ):
            return False
    return True


def build_table(
    domains: Mapping[str, Domain], path: Formula, branches: Sequence[Formula]
) -> Table | None:
    """The decision's table, or None if a location has no domain or it is too big."""
    order = locations(AnyOf((*branches, path)))
    tests: dict[str, list[Test]] = {location: [] for location in order}
    for condition in conditions(AnyOf((*branches, path))):
        tests[condition.location].append(condition.test)
    cut: list[tuple[Partition, ...]] = []
    for location in order:
        domain = domains.get(location)
        if domain is None or not _comparable(domain, tests[location]):
            return None
        found = partitions(domain, tests[location])
        if found is None:
            return None
        cut.append(found)
    columns = Columns(order, tuple(cut))
    excluded = rows_of(path, columns, positive=False)
    rows = tuple(rows_of(branch, columns) for branch in branches)
    if excluded is None or any(r is None for r in rows):
        return None
    return Table(columns, excluded, tuple(r for r in rows if r is not None))
