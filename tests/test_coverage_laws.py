"""The table behind the CAS rules, against brute force: partitions split a domain so every
test answers the same for each value in one, rows say exactly when a formula is true, and
witnesses are exactly the states no row covers."""

import itertools
import unittest
from collections.abc import Iterable
from types import MappingProxyType
from typing import Final

from hypothesis import given, settings
from hypothesis import strategies as st

from purist.semantic.coverage import (
    TRUE,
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
    Test,
    Truthy,
    build_table,
    cut_of,
    holds,
    merged,
    partitions,
    rows_of,
    witnesses,
)
from purist.semantic.domains import (
    BOOLS,
    FLOATS,
    NONE,
    Domain,
    EnumMember,
    Interval,
    Value,
    domain_of_type,
)
from purist.semantic.facts import AnyT, ClassFacts, LiteralT, NamedT, NoneT, UnionT, Variable
from purist.semantic.properties import TypeJudge

STRINGS: Final = ("a", "b", "c", "")
ENUM: Final = tuple(Value.of(EnumMember("app.S", name)) for name in ("A", "B", "C"))
OUTSIDE: Final = Value.of("not named anywhere")

bounds = st.one_of(st.none(), st.integers(-3, 3))
numbers = st.one_of(st.integers(-4, 4), st.sampled_from((-1.5, -0.5, 0.5, 1.5, 2.5))).map(float)


@st.composite
def domains(draw: st.DrawFn) -> Domain:
    kind = draw(st.sampled_from(("bool", "enum", "str", "int", "float", "optional_int")))
    match kind:
        case "bool":
            return BOOLS
        case "enum":
            return Domain(frozenset(draw(st.sets(st.sampled_from(ENUM), min_size=1))))
        case "str":
            return Domain(opened_by=("`str`",))
        case "int" | "optional_int":
            low, high = draw(bounds), draw(bounds)
            if low is not None and high is not None and low > high:
                low, high = high, low
            numbers_ = Interval(
                None if low is None else float(low),
                None if high is None else float(high),
                integral=True,
            )
            found = Domain(numbers=numbers_)
            return found.join(NONE) if kind == "optional_int" else found
        case _:
            return Domain(numbers=FLOATS)


def strategy_for(domain: Domain) -> st.SearchStrategy[Test]:
    if domain.numbers is not None:
        ops = st.sampled_from(("<", "<=", ">", ">="))
        return st.one_of(
            st.builds(Compare, ops, numbers),
            numbers.map(lambda n: Eq(Value.of(n))),
            st.just(Truthy()),
        )
    named = sorted(domain.values, key=str) or [Value.of(s) for s in STRINGS]
    return st.one_of(st.sampled_from(named).map(Eq), st.just(Truthy()))


def samples(domain: Domain, tests: Iterable[Test]) -> tuple[Value, ...]:
    """Concrete values of the domain, at and around everything the tests name."""
    found = set(domain.values)
    if domain.opened_by:
        found |= {Value.of(s) for s in STRINGS} | {OUTSIDE}
    if domain.numbers is not None:
        points = {0.0, 100.0, -100.0}
        for test in tests:
            match test:
                case Compare(bound=bound):
                    points.add(bound)
                case Eq(value=value):
                    points.update(n for n in (value.number,) if n is not None)
                case Truthy():
                    pass
        for interval_bound in (domain.numbers.low, domain.numbers.high):
            if interval_bound is not None:
                points.add(interval_bound)
        near = {p + d for p in points for d in (-1, -0.5, -0.25, 0, 0.25, 0.5, 1)}
        found |= {Value.of(n) for n in near if domain.numbers.holds(n)}
    return tuple(sorted(found, key=lambda v: (v.kind, str(v.raw))))


def evaluate(test: Test, value: Value) -> bool:
    match test:
        case Eq(value=named):
            return value == named or (
                value.number is not None
                and named.number is not None
                and value.number == named.number
            )
        case Compare(op=op, bound=bound):
            number = value.number
            if number is None:
                return False
            return {"<": number < bound, "<=": number <= bound, ">": number > bound}.get(
                op, number >= bound
            )
        case Truthy():
            return value.truthy


def contains(found: tuple[Partition, ...], partition: Partition, value: Value) -> bool:
    points = [p.value for p in found if isinstance(p, Point)]
    on_a_point = any(evaluate(Eq(p), value) for p in points)
    match partition:
        case Point(value=point):
            return evaluate(Eq(point), value)
        case NumberRange(low=low, high=high, low_closed=low_closed, high_closed=high_closed):
            number = value.number
            if number is None or on_a_point:
                return False
            above = low is None or number > low or (low_closed and number == low)
            below = high is None or number < high or (high_closed and number == high)
            return above and below
        case Other():
            return not on_a_point and value.number is None


def index_of(found: tuple[Partition, ...], value: Value) -> int:
    (index,) = (i for i, p in enumerate(found) if contains(found, p, value))
    return index


def evaluate_formula(formula: Formula, state: dict[str, Value]) -> bool:
    match formula:
        case Condition(location=location, test=test):
            return evaluate(test, state[location])
        case Not(item=item):
            return not evaluate_formula(item, state)
        case All(items=items):
            return all(evaluate_formula(i, state) for i in items)
        case AnyOf(items=items):
            return any(evaluate_formula(i, state) for i in items)


def conditions_of(location: str, tests: list[Test]) -> st.SearchStrategy[Formula]:
    return st.builds(Condition, st.just(location), st.sampled_from(tests))


def formulas(tests: dict[str, list[Test]]) -> st.SearchStrategy[Formula]:
    leaves = st.one_of(*(conditions_of(key, found) for key, found in tests.items()))
    return st.recursive(
        leaves,
        lambda inner: st.one_of(
            inner.map(Not),
            st.lists(inner, max_size=3).map(lambda items: All(tuple(items))),
            st.lists(inner, max_size=3).map(lambda items: AnyOf(tuple(items))),
        ),
        max_leaves=6,
    )


def expand(rows: Iterable[Row]) -> list[tuple[int, ...]]:
    return [state for row in rows for state in itertools.product(*(sorted(c) for c in row))]


class PartitionLawsTest(unittest.TestCase):
    @settings(max_examples=300, deadline=None)
    @given(st.data())
    def test_partitions_split_the_domain_and_each_test_agrees_within_one(
        self, data: st.DataObject
    ) -> None:
        domain = data.draw(domains())
        tests = data.draw(st.lists(strategy_for(domain), max_size=4))
        found = partitions(domain, tests)
        assert found is not None
        for value in samples(domain, tests):
            index = index_of(found, value)
            for test in tests:
                self.assertEqual(holds(test, found[index]), evaluate(test, value), (test, value))

    @settings(max_examples=300, deadline=None)
    @given(st.data())
    def test_rows_and_witnesses_match_brute_force(self, data: st.DataObject) -> None:
        domains_ = {"x": data.draw(domains()), "y": data.draw(domains())}
        tests = {
            k: data.draw(st.lists(strategy_for(d), min_size=1, max_size=3))
            for k, d in domains_.items()
        }
        branches = data.draw(st.lists(formulas(tests), min_size=1, max_size=3))
        first, second = (partitions(domains_[k], tests[k]) for k in ("x", "y"))
        assert first is not None and second is not None
        cut = (first, second)
        columns = Columns(("x", "y"), cut)
        matrix: list[Row] = []
        for branch in branches:
            rows = rows_of(branch, columns)
            assert rows is not None
            for x in samples(domains_["x"], tests["x"]):
                for y in samples(domains_["y"], tests["y"]):
                    state = (index_of(cut[0], x), index_of(cut[1], y))
                    truth = evaluate_formula(branch, {"x": x, "y": y})
                    self.assertEqual(state in expand(rows), truth, (branch, x, y))
            matrix.extend(rows)
        left = witnesses(matrix, columns.full())
        everything = set(itertools.product(*(range(len(p)) for p in cut)))
        self.assertEqual(sorted(expand(left)), sorted(everything - set(expand(matrix))))
        self.assertEqual(set(expand(merged(left))), set(expand(left)))


class TableTest(unittest.TestCase):
    def test_table_reports_dead_impossible_and_unreachable(self) -> None:
        a, b = Condition("a", Eq(Value.of(True))), Condition("b", Eq(Value.of(True)))
        table = build_table({"a": BOOLS, "b": BOOLS}, Not(a), (AnyOf((a, b)), All((a, b)), b))
        assert table is not None
        self.assertEqual([table.is_dead(i) for i in range(3)], [False, True, True])
        self.assertEqual([table.is_impossible(i) for i in range(3)], [False, True, False])
        self.assertFalse(table.is_unreachable())
        self.assertEqual(table.to_default(), ((frozenset({0}), frozenset({0})),))
        self.assertEqual(table.columns.describe(table.to_default()[0]), "a=False, b=False")
        self.assertEqual(table.columns.describe(table.columns.full()), "every value")
        dead = build_table({"a": BOOLS}, All((a, Not(a))), (a,))
        assert dead is not None
        self.assertTrue(dead.is_unreachable())

    def test_table_refuses_what_it_cannot_decide(self) -> None:
        member = Condition("s", Eq(Value.of(EnumMember("app.S", "A"))))
        self.assertIsNone(build_table({}, TRUE, (member,)))
        self.assertIsNone(build_table({"s": Domain(frozenset({Value.of(1)}))}, TRUE, (member,)))
        many = Domain(numbers=FLOATS)
        tests = tuple(Condition("x", Compare("<", float(n))) for n in range(40))
        self.assertIsNone(build_table({"x": many}, TRUE, tests))

    def test_cut_of_puts_each_comparison_between_two_integers(self) -> None:
        self.assertEqual(
            [cut_of(Compare(op, 400.0)) for op in ("<", ">=", "<=", ">")],
            [399.5, 399.5, 400.5, 400.5],
        )

    def test_partitions_name_their_values(self) -> None:
        found = partitions(
            Domain(numbers=Interval(0.0, None, integral=True)), (Compare("<", 10.0),)
        )
        self.assertEqual([str(p) for p in found or ()], ["[0, 10)", "10", "(10, ∞)"])
        self.assertEqual(str(Other()), "other values")
        self.assertEqual(str(NumberRange(None, 1.5, False, True)), "(-∞, 1.5]")

    def test_formulas_too_big_to_list_are_refused(self) -> None:
        x, y = Condition("x", Eq(Value.of(True))), Condition("y", Eq(Value.of(True)))
        columns = Columns(("x", "y"), ((Point(Value.of(False)), Point(Value.of(True))),) * 2)
        big = AnyOf((x,) * 300)
        self.assertIsNone(rows_of(big, columns))
        self.assertIsNone(rows_of(All((big,)), columns))
        self.assertIsNone(rows_of(AnyOf((big,)), columns))
        self.assertIsNone(rows_of(All((AnyOf((x, y)),) * 9), columns))
        self.assertIsNone(build_table({"x": BOOLS, "y": BOOLS}, All((x,) * 300), (x,)))
        self.assertEqual(columns.describe((frozenset({1}), frozenset({0})), ("x",)), "x=True")


class DomainTest(unittest.TestCase):
    def test_joined_domains_hold_both(self) -> None:
        a = Domain(numbers=Interval(0.0, 5.0, integral=True))
        b = Domain(numbers=Interval(-2.0, 3.0, integral=False))
        self.assertEqual(a.join(b).numbers, Interval(-2.0, 5.0, integral=False))
        self.assertEqual(a.join(Domain(numbers=FLOATS)).numbers, FLOATS)
        many = Domain(frozenset(Value.of(n) for n in range(40)))
        other = Domain(frozenset(Value.of(n) for n in range(40, 80)))
        joined = many.join(other)
        self.assertEqual((joined.values, joined.opened_by), (frozenset(), ("too many values",)))

    def test_domain_of_type_reads_literals_and_unions(self) -> None:
        judge = TypeJudge(MappingProxyType({}), frozenset(), frozenset())
        self.assertEqual(
            domain_of_type(UnionT((LiteralT("builtins.str", "'a'"), NoneT())), judge),
            Domain(frozenset({Value.of("a"), Value.of(None)})),
        )
        self.assertIsNone(domain_of_type(UnionT((NamedT("builtins.int"), AnyT())), judge))
        self.assertIsNone(domain_of_type(LiteralT("builtins.str", "not python"), judge))
        self.assertIsNone(domain_of_type(LiteralT("builtins.bytes", "b'a'"), judge))
        self.assertIsNone(domain_of_type(LiteralT("builtins.str", "b'a'"), judge))
        self.assertIsNone(domain_of_type(NamedT("app.Thing"), judge))

    def test_domain_of_type_reads_enum_literals(self) -> None:
        member = Variable("A", NamedT("app.S"), is_final=True)
        enum = ClassFacts(
            fullname="app.S",
            module="app",
            ancestors=("app.S", "enum.Enum", "builtins.object"),
            is_protocol=False,
            is_enum=True,
            is_final=False,
            is_abstract=False,
            is_exception=False,
            is_named_tuple=False,
            is_newtype=False,
            frozen_record=None,
            fields=(),
            class_attributes=(member, Variable("_ignore_", NamedT("builtins.str"), False)),
        )
        judge = TypeJudge(MappingProxyType({"app.S": enum}), frozenset(), frozenset())
        self.assertEqual(
            domain_of_type(LiteralT("app.S", "app.S.A"), judge),
            Domain(frozenset({Value.of(EnumMember("app.S", "A"))})),
        )
        self.assertEqual(domain_of_type(NamedT("app.S"), judge), Domain(frozenset(ENUM[:1])))
