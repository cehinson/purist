"""CAS001 to CAS006, SUM010 and SUM012, and the widened SUM001, SUM005, SUM006 and SUM009:
every state reaches a branch written for it, and states are closed types."""

import dataclasses
import unittest
from typing import Final, override

from purist.config.model import Config, ProjectKind, Zone
from purist.semantic.domains import Value
from purist.syntax.engine import SyntaxRule
from purist.syntax.rules import coverage, shapes, states, sumtypes, variants
from purist.syntax.values import declaring_field
from tests.support import DEFAULT_CONFIG, RuleTestCase, run, run_typed, typed_view

NEW: Final = frozenset(
    {"CAS001", "CAS002", "CAS003", "CAS004", "CAS005", "CAS006", "SUM009", "SUM010", "SUM012"}
)
ENABLED: Final = dataclasses.replace(DEFAULT_CONFIG, enable=NEW)


def _rules(*ids: str) -> tuple[SyntaxRule, ...]:
    every = (*coverage.RULES, *states.RULES, *sumtypes.RULES, *variants.RULES, *shapes.RULES)
    return tuple(rule for rule in every if rule.meta.id in ids)


class CoverageTestCase(RuleTestCase):
    """Runs the rules with the opt-in ones turned on."""

    @override
    def assert_typed_marks(
        self,
        source: str,
        *,
        zone: Zone = Zone.CORE,
        module: str | None = None,
        is_test: bool = False,
        config: Config = ENABLED,
    ) -> None:
        super().assert_typed_marks(source, zone=zone, module=module, is_test=is_test, config=config)


class DeadBranchTest(CoverageTestCase):
    rules = _rules("CAS001")

    def test_cas001_branches_earlier_ones_cover_reported(self) -> None:
        self.assert_typed_marks(
            """
            from typing import TYPE_CHECKING

            def needs_audit() -> bool: ...

            def can_edit(is_owner: bool, is_admin: bool) -> bool:
                if is_owner or is_admin:
                    return True
                elif is_admin and not is_owner:  # E: CAS001
                    return needs_audit()
                return False

            def describe(start: int | None, end: int | None) -> str:
                if start is not None:
                    return "from"
                elif start is not None and end is not None:  # E: CAS001
                    return "range"
                return ""

            def grade(score: int) -> str:
                if score >= 50:
                    return "pass"
                elif score >= 90:  # E: CAS001
                    return "distinction"
                return "fail"

            def cascade(score: int) -> str:
                if score >= 90:
                    return "distinction"
                elif score >= 50:
                    return "pass"
                return "fail"

            def deliberate(flag: bool) -> int:
                if flag:
                    return 1
                elif not flag:
                    return 2
                elif flag:
                    raise AssertionError
                if TYPE_CHECKING:
                    return 3
                return 0
            """
        )

    def test_cas001_branches_outside_a_bound_reported(self) -> None:
        self.assert_typed_marks(
            """
            from typing import Annotated
            from annotated_types import Ge, Le

            def a(items: list[int]) -> int:
                n = len(items)
                if n < 0:  # E: CAS001
                    return -1
                return n

            def b(items: list[int]) -> int:
                if len(items) < 0:  # E: CAS001
                    return -1
                return 1

            def set_volume(pct: Annotated[int, Ge(0), Le(100)]) -> int:
                if pct > 100:  # E: CAS001
                    pct = 100
                return pct

            def clamp(pct: int) -> int:
                if pct > 100:
                    pct = 100
                return pct

            def parse_port(raw: str) -> int:
                port = int(raw)
                if port < 0:
                    return -1
                return port
            """
        )


class CombinationTest(CoverageTestCase):
    rules = _rules("CAS002")

    def test_cas002_each_unlisted_combination_reported(self) -> None:
        self.assert_typed_marks(
            """
            from enum import Enum

            class State(Enum):
                IDLE = 1
                RUNNING = 2
                PAUSED = 3

            class Event(Enum):
                START = 1
                PAUSE = 2
                STOP = 3

            def badge(is_member: bool, is_trial: bool) -> str:
                if is_member and not is_trial:  # E: CAS002, CAS002
                    return "Member"
                if is_trial and not is_member:
                    return "Trial"
                return "Guest"

            def next_state(state: State, event: Event) -> State:
                if state is State.IDLE and event is Event.START:  # E: CAS002, CAS002
                    return State.RUNNING
                if state is State.RUNNING and event is Event.PAUSE:
                    return State.PAUSED
                if state is State.PAUSED and event is Event.START:
                    return State.RUNNING
                return state

            def guard(enabled: bool, dry_run: bool) -> None:
                if not enabled:
                    return None
                if dry_run:
                    print("dry")

            def special(is_admin: bool, beta: bool, user: str | None) -> int:
                if user is None:
                    return 0
                if is_admin and beta:
                    return 1
                return 2

            def listed(is_member: bool, is_trial: bool) -> str:
                if is_member and is_trial:
                    return "both"
                elif is_member and not is_trial:
                    return "member"
                elif not is_member and is_trial:
                    return "trial"
                elif not is_member and not is_trial:
                    return "guest"
                raise AssertionError
            """
        )

    def test_cas002_names_the_combinations_grouped_by_first_value(self) -> None:
        found = run_typed(
            """
            def badge(is_member: bool, is_trial: bool) -> str:
                if is_member and not is_trial:
                    return "Member"
                if is_trial and not is_member:
                    return "Trial"
                return "Guest"
            """,
            self.rules,
            config=ENABLED,
        )
        self.assertEqual(
            sorted(d.what for d in found),
            [
                "is_member=False, is_trial=False: no branch takes it, so it gets the default"
                " (`return 'Guest'`)",
                "is_member=True, is_trial=True: no branch takes it, so it gets the default"
                " (`return 'Guest'`)",
            ],
        )


class GapTest(CoverageTestCase):
    rules = _rules("CAS003")

    def test_cas003_points_and_ranges_left_out_reported(self) -> None:
        self.assert_typed_marks(
            """
            from decimal import Decimal

            def shipping(weight_kg: float) -> Decimal:
                if weight_kg < 1:  # E: CAS003
                    return Decimal("4.99")
                elif 2 <= weight_kg < 10:
                    return Decimal("9.99")
                elif weight_kg >= 10:
                    return Decimal("19.99")
                raise ValueError(weight_kg)

            def score(score: int) -> str:
                status = ""
                if score < 50:  # E: CAS003
                    status = "fail"
                elif score > 50:
                    status = "pass"
                return status

            def open_gap(x: float) -> int:
                if x <= 1:  # E: CAS003
                    return 1
                elif x >= 2:
                    return 2
                raise ValueError(x)

            def sign(x: int) -> int:
                if x < 0:
                    return -1
                if x > 0:
                    return 1
                return 0

            def age(age: int) -> str:
                if age < 13:
                    return "child"
                if age >= 65:
                    return "senior"
                return "adult"

            def other(x: int) -> int:
                if x != 1:
                    return 1
                elif x > 5:
                    return 2
                return 0
            """
        )


class WrittenValuesTest(CoverageTestCase):
    rules = _rules("CAS004", "CAS005", "SUM006")

    def test_cas004_cas005_and_sum006_on_values_the_project_writes(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass, replace

            @dataclass(frozen=True)
            class Order:
                id: int
                status: str  # E: SUM006

            def open_order(i: int) -> Order:
                return Order(id=i, status="open")

            def pay(order: Order) -> Order:
                return replace(order, status="paid")

            def refund(order: Order) -> Order:
                return replace(order, status="refunded")

            def label(order: Order) -> str:
                if order.status == "open":  # E: CAS004
                    return "Awaiting payment"
                elif order.status == "paid":
                    return "Paid"
                return "?"

            def label_ok(order: Order) -> str:
                if order.status == "open":
                    return "Awaiting payment"
                elif order.status == "paid":
                    return "Paid"
                return order.status.title()

            def typo(order: Order) -> bool:
                if order.status == "canceled":  # E: CAS005
                    return True
                return False

            def typo_in_a_mixed_condition(order: Order, other: Order) -> bool:
                return order.status != "piad" or order.id < other.id  # E: CAS005

            def typo_reversed(order: Order) -> bool:
                return "opne" == order.status  # E: CAS005

            def typo_in_a_set(order: Order) -> bool:
                return order.status in ("open", "payed")  # E: CAS005

            def typo_in_a_case(order: Order) -> str:
                match order.status:
                    case "open" | "refnded":  # E: CAS005
                        return "a"
                    case _:
                        return "b"
            """
        )

    def test_cas004_finding_points_at_the_write(self) -> None:
        found = run_typed(
            """
            from dataclasses import dataclass, replace

            @dataclass(frozen=True)
            class Order:
                status: str

            def new() -> Order:
                return Order(status="open")

            def pay(order: Order) -> Order:
                return replace(order, status="paid")

            def label(order: Order) -> str:
                if order.status == "open":
                    return "a"
                elif order.status == "closed":
                    return "b"
                return "?"
            """,
            self.rules,
            config=ENABLED,
        )
        (finding,) = (d for d in found if d.rule_id == "CAS004")
        self.assertEqual([span.line for span in finding.related], [12])
        self.assertIn("'paid', set at test.py:12", finding.what)

    def test_cas004_parameter_values_from_call_sites(self) -> None:
        self.assert_typed_marks(
            """
            class Doc: ...

            def render(doc: Doc, fmt: str) -> str:
                if fmt == "json":  # E: CAS004
                    return "{}"
                elif fmt == "yaml":
                    return ""
                raise ValueError(fmt)

            def cli(doc: Doc) -> None:
                render(doc, "json")
                render(doc, "toml")

            def callback(doc: Doc, fmt: str) -> str:
                if fmt == "json":
                    return "{}"
                elif fmt == "yaml":
                    return ""
                raise ValueError(fmt)

            def register(f: object) -> None: ...

            def wire(doc: Doc) -> None:
                register(callback)
                callback(doc, "toml")
            """
        )

    def test_cas004_and_cas005_quiet_on_open_and_library_fields(self) -> None:
        source = """
            from dataclasses import dataclass, replace

            @dataclass(frozen=True)
            class Order:
                status: str  # E: SUM006
                kind: str = "a"

            def load(row: dict[str, str]) -> Order:
                return Order(status=row["status"])

            def pay(order: Order) -> Order:
                return replace(order, status="paid")

            def label(order: Order) -> str:
                if order.status == "open":
                    return "a"
                elif order.status == "canceled":
                    return "b"
                if order.kind == "b":
                    return "c"
                return "?"
            """
        self.assert_typed_marks(source)
        library = dataclasses.replace(ENABLED, kind=ProjectKind.LIBRARY)
        self.assert_typed_marks(
            """
            from dataclasses import dataclass, replace

            @dataclass(frozen=True)
            class Order:
                status: str  # E: SUM006

            def pay(order: Order) -> Order:
                return replace(order, status="paid")

            def label(order: Order) -> str:
                if order.status == "open":
                    return "a"
                elif order.status == "paid":
                    return "b"
                return "?"
            """,
            config=library,
        )

    def test_sum006_int_codes_and_constant_groups_reported(self) -> None:
        found = run_typed(
            """
            from dataclasses import dataclass, replace
            from typing import Final

            STATE_PENDING: Final = 0
            STATE_RUNNING: Final = 1
            STATE_DONE: Final = 2

            @dataclass(frozen=True)
            class Job:
                state: int

            @dataclass(frozen=True)
            class Cart:
                count: int

            def new() -> Job:
                return Job(state=STATE_PENDING)

            def run(job: Job) -> Job:
                return replace(job, state=STATE_RUNNING)

            def done(job: Job) -> Job:
                return replace(job, state=STATE_DONE)

            def show(job: Job) -> str:
                if job.state == STATE_PENDING:
                    return "pending"
                elif job.state == STATE_RUNNING:
                    return "running"
                return "done"

            def empty() -> Cart:
                return Cart(count=0)

            def label(cart: Cart) -> str:
                if cart.count == 0:
                    return "no items"
                elif cart.count == 1:
                    return "1 item"
                return f"{cart.count + 0} items"
            """,
            _rules("SUM006"),
            config=ENABLED,
        )
        self.assertEqual(
            [d.what for d in found],
            [
                "`Job.state` is an `int` used only as a code: the project sets it to 0, 1, 2"
                " and only compares it for equality; the constants `STATE_PENDING`,"
                " `STATE_RUNNING`, `STATE_DONE` name them"
            ],
        )


class StatesTest(CoverageTestCase):
    rules = _rules("SUM010", "SUM012")

    def test_sum010_and_sum012_in_core(self) -> None:
        source = """
            from dataclasses import dataclass
            from enum import Enum

            class Format(Enum):
                CSV = 1
                JSON = 2

            def sync(dry_run: bool, force: bool) -> None:
                if dry_run and force:  # E: SUM010
                    raise ValueError("pick one")

            def export(fmt: Format, compress: bool) -> bytes:
                if fmt is Format.CSV and compress:  # E: SUM010
                    raise ValueError("CSV can't be compressed")
                return b""

            def check(retries: int) -> None:
                if retries < 0:
                    raise ValueError(retries)

            @dataclass(frozen=True)
            class Order:
                status: str

            def load(payload: dict[str, str]) -> Order:
                return Order(status=payload["status"])

            def route(order: Order) -> int:
                match order.status:  # E: SUM012
                    case "open":
                        return 1
                    case "paid":
                        return 2
                    case _:
                        return 0
            """
        self.assert_typed_marks(source)
        found = run_typed(source, self.rules, config=ENABLED)
        self.assertIn(
            "`dry_run` and `force` exclude each other: 3 valid states held in a type that allows 4",
            [d.what for d in found],
        )
        self.assertEqual(run_typed(source, self.rules, zone=Zone.SHELL, config=ENABLED), ())


class ThresholdTest(CoverageTestCase):
    rules = _rules("CAS006")

    def test_cas006_thresholds_one_apart_reported_at_both(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Resp:
                status: int

            class ApiError(Exception): ...

            def retry(r: Resp) -> None: ...

            def api(resp: Resp) -> None:
                if resp.status >= 400:  # E: CAS006
                    raise ApiError(resp)

            def retrying(resp: Resp) -> None:
                if resp.status > 400:  # E: CAS006
                    retry(resp)

            def fine(resp: Resp) -> None:
                if resp.status >= 500:
                    retry(resp)
            """
        )


class TupleMatchTest(CoverageTestCase):
    rules = _rules("SUM001", "SUM005")

    def test_sum005_and_sum001_on_tuple_matches(self) -> None:
        self.assert_typed_marks(
            """
            from enum import Enum

            class State(Enum):
                IDLE = 1
                RUNNING = 2
                PAUSED = 3

            def m(a: bool, b: bool) -> int:
                match (a, b):  # E: SUM005
                    case (True, True):
                        return 1
                    case (True, False):
                        return 2
                    case (False, True):
                        return 3
                return 0

            def m_ok(state: State, paid: bool) -> int:
                match (state, paid):
                    case (State.IDLE, True):
                        return 1
                    case (State.IDLE, False):
                        return 2
                    case (State.RUNNING | State.PAUSED, _):
                        return 3

            def wild(status: State, retry: bool) -> int:
                match (status, retry):  # E: SUM005
                    case (State.IDLE, True):
                        return 1
                    case (_, False):  # E: SUM001
                        return 2
                    case (State.RUNNING, True):
                        return 3
                return 0
            """
        )

    def test_sum005_names_the_missing_case(self) -> None:
        found = run_typed(
            """
            def m(a: bool, b: bool) -> int:
                match (a, b):
                    case (True, True):
                        return 1
                    case (True, False):
                        return 2
                    case (False, True):
                        return 3
                return 0
            """,
            self.rules,
            config=ENABLED,
        )
        self.assertEqual(
            [(d.what, d.fix) for d in found],
            [
                (
                    "match on `(a, b)` has no case for `(False, False)`",
                    "add `case (False, False):`; cases that do the same can share one or-pattern.",
                )
            ],
        )


class ConstructionTest(CoverageTestCase):
    rules = _rules("SUM009")

    def test_sum009_tag_that_decides_which_fields_are_set(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from datetime import datetime
            from typing import Literal

            @dataclass(frozen=True)
            class Payment:  # E: SUM009
                status: Literal["pending", "settled", "failed"]
                settled_at: datetime | None
                error: str | None

            def a() -> Payment:
                return Payment("pending", None, None)

            def b(now: datetime) -> Payment:
                return Payment("settled", now, None)

            def c(reason: str) -> Payment:
                return Payment("failed", None, reason)

            @dataclass(frozen=True)
            class Point:
                x: int
                y: int

            def p(x: int, y: int) -> Point:
                Point(0, 0)
                return Point(x, y)
            """
        )


FORMS: Final = """
from typing import Annotated, Literal, Optional
from pydantic import Field
from annotated_types import Gt, Lt, Interval

def lit(mode: Literal["a", "b"]) -> int:
    if mode == "a":
        return 1
    elif mode == "b":
        return 2
    elif mode == "c":
        return 3
    return 0

def opt(flag: Optional[bool]) -> int:
    if flag is None:
        return 4
    elif flag:
        return 5
    elif not flag:
        return 6
    elif flag is False:  # E: CAS001
        return 7
    return 0

def fl(x: float) -> int:
    if x < 1.5:
        return 1
    elif x > 1.5:
        return 2
    return 0

def st(s: str) -> int:
    if s == "a":
        return 3
    elif s in ("a", "b"):
        return 4
    elif s not in ["c"]:
        return 5
    return 0

def ob(b: bool | None) -> int:
    if b is not None and b:
        return 6
    elif b is not None and not b:
        return 7
    elif b is None:
        return 8
    elif b:  # E: CAS001
        return 9
    return 0

def neg(x: int) -> int:
    if x < -1:
        return 1
    elif x > -1:
        return 2
    return 0

def inf(x: float) -> int:
    if x < float("inf"):
        return 3
    if x == -2:
        return 4
    elif x in {-2, 3}:
        return 5
    return 0

def field(
    p: Annotated[int, Field(ge=0, lt=10)],
    q: Annotated[int, Gt(-1), Lt(5)],
    r: Annotated[float, Interval(ge=0)],
) -> int:
    if p < 0:  # E: CAS001
        return 1
    if p >= 10:  # E: CAS001
        return 2
    if q > 5:  # E: CAS001
        return 3
    if r < 0:  # E: CAS001
        return 4
    return 0

def matches(a: bool, b: bool | None) -> int:
    match (a, b):
        case (True, None):
            return 1
        case (True, True) | (True, False):
            return 2
        case (False, x) if x:
            return 3
        case (False, None as y):
            return 4
        case (False, False):
            return 5
        case (False, True):
            return 6
    return 0

def lits(c: Literal[1, 2]) -> int:
    match c:
        case 1:
            return 6
        case 3:
            return 8
    return 0

def star(a: bool, b: bool) -> int:
    match (a, b, a):
        case (True, *rest):
            return 9
    return 0

def guards(a: bool, b: bool) -> int:
    match a:
        case True if b:
            return 1
        case True if not b:
            return 2
        case False:
            return 3
        case True:  # E: CAS001
            return 4
    return 0

def constants(a: bool) -> int:
    if True:
        return 1
    if False:
        return 2
    return 0
"""
"""Tests of each form purist reads; the first line is blank, so line numbers are one more."""


class FormsTest(CoverageTestCase):
    rules = _rules("CAS001", "CAS002", "CAS003")

    def test_cas001_on_every_form_with_types(self) -> None:
        self.assert_typed_marks(FORMS)

    def test_cas001_without_types_reads_annotations_but_not_bounds(self) -> None:
        found = run(FORMS, self.rules, config=ENABLED)
        self.assertEqual(sorted(d.span.line for d in found), [22, 49, 122])


class EdgeTest(CoverageTestCase):
    rules = _rules("CAS001", "CAS002", "CAS003", "CAS004", "CAS005", "CAS006", "SUM005")

    def test_each_rule_on_its_edge_cases(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass, replace
            from typing import assert_never

            @dataclass(frozen=True)
            class Order:
                status: str
                count: int
                level: int
                ratio: float
                label: str

            def new(raw: str) -> Order:
                return Order(status="open", count=0, level=1, ratio=0.5, label=raw)

            def labelled(order: Order) -> Order:
                return replace(order, label="x")

            def pay(order: Order) -> Order:
                return replace(order, status="paid", count=order.count + 1)

            def exhausted(a: bool) -> int:
                if a:
                    return 1
                elif not a:
                    return 2
                if a:  # E: CAS001
                    return 3
                print(a)
                if a:
                    print(a)
                return 0

            def ruled_out(x: int, y: bool) -> int:
                if x < 0:
                    return 0
                print(x)
                if y:
                    return 1
                elif x < -5:  # E: CAS001
                    return 2
                return 3

            def defensive(a: bool) -> int:
                if a:
                    return 1
                elif not a:
                    return 2
                elif a:
                    assert False
                elif not a:
                    assert_never(a)
                return 0

            def numbers(a: bool, x: int) -> int:
                if a and x > 5:
                    return 1
                elif a and x < 0:
                    return 2
                return 0

            def none_default(x: int) -> int | None:
                if x < 0:  # E: CAS003
                    return 1
                elif x > 5:
                    return 2
                return None

            def open_label(order: Order) -> int:
                if order.label == "x":
                    return 1
                elif order.label == "y":
                    return 2
                return 0

            def same_branch(x: int) -> int:
                if x < 0 or x > 0:
                    return 1
                return 0

            def outside_path(x: int) -> int:
                if x == 0:
                    return 0
                print(x)
                if x < -1:
                    return 1
                elif x > 0:
                    return 2
                return 3

            def not_written(order: Order) -> str:
                if order.status == "open":
                    return "a"
                elif order.status == "paid":
                    return "b"
                elif order.status != "zzz":  # E: CAS001, CAS005
                    return "c"
                return "?"

            def negated(order: Order) -> str:
                if not order.status == "paid" and order.status == "open":
                    return "a"
                elif order.status:
                    return "c"
                return "?"

            def levelled(order: Order) -> str:
                if order.level > 0:
                    return "d"
                return "?"

            def counted(order: Order) -> int:
                if order.count > 3:  # E: CAS006
                    return 1
                if order.count >= 3:  # E: CAS006
                    return 2
                if order.ratio > 1:
                    return 3
                total = 0
                total += order.level
                return sum([order.level]) + total

            def partly(a: bool, b: bool) -> int:
                match (a, b):
                    case (True, _):
                        return 1
                    case (False, True):
                        return 2
                    case _:
                        return 3

            def missing(a: bool, b: bool) -> int:
                match (a, b):  # E: SUM005
                    case (True, True):
                        return 1
                    case (True, False):
                        return 2
                return 0

            def uncertain(a: bool, s: str) -> int:
                match (a, s):
                    case (True, "x"):
                        return 1
                return 0
            """
        )


READER: Final = """
from enum import Enum, IntEnum
from typing import Annotated, Final, Optional
from annotated_types import Ge
from pydantic import Field

LIMIT: Final = 3

class Status(Enum):
    A = 1
    B = 2

class Code(IntEnum):
    X = 1
    Y = 2

def in_with(a: bool, path: str) -> int:
    with open(path) as f:
        if a:
            return 1
        elif a:  # E: CAS001
            return 2
    return 0

def in_try(a: bool) -> int:
    try:
        if a:
            return 1
        elif a:  # E: CAS001
            return 2
    except ValueError:
        pass
    finally:
        print(a)
    return 0

def guard_unread(a: bool, xs: list[int]) -> int:
    match a:
        case True if xs[0]:
            return 1
        case True:
            return 2
    return 0

def mixed(code: Code) -> int:
    if code == 1:
        return 1
    elif code == 1:
        return 2
    return 0

def in_names(s: str, names: list[str], a: bool) -> int:
    if a or s in names:
        return 1
    elif a:
        return 2
    if a or "x" in s:
        return 3
    elif a:
        return 4
    return 0

class Holder:
    VALUE = 1

def not_enum(x: int, a: bool) -> int:
    if a or x == Holder.VALUE:
        return 1
    elif a:
        return 2
    return 0

def huge(x: float, a: bool) -> int:
    if a or x < 1e999:
        return 1
    elif a:
        return 2
    return 0

def constants(x: int, s: Status) -> int:
    if x == LIMIT:
        return 1
    elif x == LIMIT:  # E: CAS001
        return 2
    if s is Status.A:
        return 3
    elif s is Status.A:  # E: CAS001
        return 4
    return 0

def tuples(a: bool, b: bool, s: Status) -> int:
    match (a, b):
        case (True, True, True):
            return 1
        case (True, *rest):
            return 2
    match (a, b):
        case (True, Status()):
            return 3
        case (True, True):
            return 4
    match (a, b):
        case (True, True) | (Status(), True):
            return 5
        case (True, True):
            return 6
    match a:
        case (True as y) as z:
            return 7
    return 0

def passing(a: bool) -> None:
    if a:
        print(a)
    elif not a:
        print(a)
    else:
        pass

def scoped(a: bool) -> int:
    if a:
        return 1
    print(a)
    if a:  # E: CAS001
        return 2
    return 0

def annotated(p: Annotated[int, "doc", Ge(LIMIT), Field(description="x", ge=LIMIT)]) -> int:
    if p < 0:
        return 1
    return 0

def fast(a: Optional[int], b: "bool", c: list[int], d: None) -> int:
    if a is None:
        return 1
    elif a is None:  # E: CAS001
        return 2
    return 0

def outer() -> None:
    def inner(fmt: str) -> str:
        if fmt == "json":
            return "{}"
        elif fmt == "yaml":
            return ""
        raise ValueError(fmt)

    inner("toml")

def unreachable(a: bool, s: Status) -> int:
    if not isinstance(a, bool):
        if s is Status.A:
            return 1
        elif s is Status.A:  # E: CAS001
            return 2
    return 0
"""


class ReaderTest(CoverageTestCase):
    rules = _rules("CAS001", "CAS004")

    def test_decisions_read_what_they_can_and_skip_the_rest(self) -> None:
        self.assert_typed_marks(READER)

    def test_decisions_without_types_skip_constants_and_members(self) -> None:
        found = run(READER, self.rules, config=ENABLED)
        self.assertEqual(sorted(d.span.line for d in found), [21, 29, 124, 136])


WRITES: Final = """
from dataclasses import dataclass, field, replace
from enum import IntEnum
from pathlib import Path
from typing import Final
from pydantic import BaseModel

LIMIT: Final = 3
TWICE = 1
TWICE = 2
lower = 5
NEG: Final = -2
HUGE: Final = 1e999
NEG_HUGE: Final = -1e999

class Code(IntEnum):
    X = 1
    Y = 2

@dataclass(frozen=True)
class Order:
    status: str
    code: int = 0
    ratio: float = 0.5
    tags: tuple[str, ...] = field(default_factory=tuple)
    kind: str = field(default="plain")

    def again(self) -> "Order":
        return type(self)("again")

    def copy(self) -> "Order":
        return self.__class__("copied")

class Model(BaseModel):
    name: str

class Mutable:
    def __init__(self) -> None:
        self.state = "new"
        self.count = 0

def build(flag: bool, order: Order, kw: dict[str, str]) -> list[object]:
    first = Order(status="a" if flag else "b", code=NEG)
    second = Order(status=order.status, code=Code.X)
    third = Order(**kw)
    model = Model(name="x")
    other = replace(Path("x"), name="y")
    return [first, second, third, model, other, type(order)("t")]

def change(m: Mutable, p: Path) -> None:
    setattr(m, "state", "done")
    setattr(p, "name", 1)
    m.state, m.count = "x", 1
    m.count += 1

def render(fmt: str, level: int = LIMIT, *, scale: int = HUGE) -> str:
    return fmt

def calls(args: list[str]) -> None:
    render("json")
    render(*args)
    render("toml", 2, scale=1)
"""


class WritesTest(unittest.TestCase):
    def test_writes_give_each_field_its_values_or_open_it(self) -> None:
        view = typed_view(WRITES)
        found = {
            name.removeprefix("app.domain.mod."): (
                sorted(str(v) for v in values.domain.values),
                values.domain.is_closed,
            )
            for name, values in view.field_values.items()
        }
        self.assertEqual(
            found,
            {
                "Model.name": (["'x'"], False),
                "Mutable.count": (["0"], False),
                "Mutable.state": (["'done'", "'new'"], False),
                "Order.code": (["-2", "0", "Code.X"], False),
                "Order.kind": (["'plain'"], False),
                "Order.status": (["'a'", "'again'", "'b'", "'copied'", "'t'"], False),
                "render(fmt)": (["'json'", "'toml'"], False),
                "render(level)": (["2", "3"], False),
                "render(scale)": (["1"], False),
            },
        )
        self.assertEqual(
            dict(view.constants),
            {"app.domain.mod.LIMIT": Value.of(3), "app.domain.mod.NEG": Value.of(-2)},
        )
        self.assertEqual(
            {owner: [c.shapes for c in calls] for owner, calls in view.constructions.items()},
            {
                "app.domain.mod.Order": [()] * 6,
                "app.domain.mod.Model": [(("name", Value.of("x")),)],
            },
        )

    def test_declaring_field_of_an_unknown_class_is_none(self) -> None:
        view = typed_view("x = 1\n")
        self.assertIsNone(declaring_field("app.Missing", "x", view))

    def test_writes_purist_cannot_follow_open_the_field(self) -> None:
        view = typed_view(
            """
from dataclasses import dataclass, field, replace
from typing import Any, Self

@dataclass(frozen=True)
class Order:
    status: str
    label: str = field(default_factory=str)

    @classmethod
    def make(cls) -> Self:
        return cls("made")

@dataclass(frozen=True)
class Other:
    name: str

KINDS = (Other,)

def anything() -> Any: ...

def varargs(*names: str) -> None: ...

def needs(*, mode: str) -> str:
    return mode

def writes(o: Order, attr: str) -> object:
    setattr(anything(), "status", "x")
    setattr(o, attr, "y")
    varargs("a")
    needs()
    return replace(anything(), status="z")

def built() -> object:
    return type(Order("a"))("b")
"""
        )
        found = {
            name.removeprefix("app.domain.mod."): (
                sorted(str(v) for v in values.domain.values),
                values.domain.opened_by,
            )
            for name, values in view.field_values.items()
        }
        self.assertEqual(
            found,
            {
                "Order.label": ([], ("test.py:8", "test.py:29 (set by `setattr`)")),
                "Order.status": (["'a'", "'b'", "'made'"], ("test.py:29 (set by `setattr`)",)),
                "Other.name": ([], ("test.py:18 (passed on as a value)",)),
            },
        )


class TupleWildcardTest(CoverageTestCase):
    rules = _rules("SUM001")

    def test_sum001_wildcards_in_tuple_patterns(self) -> None:
        self.assert_typed_marks(
            """
            from enum import Enum
            from typing import Literal, assert_never

            class State(Enum):
                IDLE = 1
                RUNNING = 2

            def every(state: State, mode: Literal["a", "b"], flag: bool) -> int:
                match (state, mode, flag):
                    case (State.IDLE, "a", _):
                        return 1
                    case (State.RUNNING, "a", True) | (State.RUNNING, _, False):  # E: SUM001
                        return 2
                    case ((State.IDLE, "b", True) as whole) if whole:
                        return 3
                    case (State.IDLE, "b", True, None):
                        return 4
                    case (State.IDLE, "b", True) as whole:
                        return 5
                    case _:  # E: SUM001
                        return 6

            def never(state: State, flag: bool) -> int:
                match (state, flag):
                    case (State.IDLE, _):
                        return 1
                    case (State.RUNNING, _):
                        return 2
                    case _:
                        assert_never(state)

            def counted(n: int, flag: bool) -> int:
                match (n, flag):
                    case (1, _):
                        return 1
                    case _:
                        return 2

            def plain(flag: bool, other: bool | None) -> int:
                match (flag, other):
                    case (True, _):
                        return 1
                    case _:
                        return 2
            """
        )


class ConstructionEdgeTest(CoverageTestCase):
    rules = _rules("SUM009")

    def test_sum009_quiet_without_a_consistent_pattern(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from typing import Literal

            Status = Literal["new", "done"]

            @dataclass(frozen=True)
            class Unread:
                status: Status
                error: str | None

            @dataclass(frozen=True)
            class Same:
                status: Status
                error: str | None

            @dataclass(frozen=True)
            class Mixed:
                status: Status
                error: str | None

            @dataclass(frozen=True)
            class Open:
                status: Status
                error: str | None

            def unread(kw: dict[str, str]) -> list[object]:
                return [Unread("new", None), Unread("done", "x"), Unread(**kw)]

            def same() -> list[object]:
                return [Same("new", "a"), Same("done", "b"), Same("new", "c")]

            def mixed() -> list[object]:
                return [Mixed("new", None), Mixed("done", "b"), Mixed("new", "c")]

            def opened(status: Status) -> list[object]:
                return [Open(status, None), Open("done", "b"), Open("new", None)]
            """
        )


class IntCodeTest(CoverageTestCase):
    rules = _rules("SUM006")

    def test_sum006_names_a_constant_group_only_when_it_matches(self) -> None:
        found = run_typed(
            """
            from dataclasses import dataclass, replace
            from typing import Final

            MODE_A: Final = 0
            MODE_B: Final = 1
            MODE_C: Final = 7
            KIND_A: Final = 0
            OTHER: Final = 1

            @dataclass(frozen=True)
            class Job:
                mode: int
                kind: int

            def new() -> Job:
                return Job(mode=MODE_A, kind=KIND_A)

            def run(job: Job) -> Job:
                return replace(job, mode=MODE_B, kind=OTHER)

            def show(job: Job) -> str:
                if job.mode == MODE_A:
                    return "a"
                elif job.mode == MODE_B:
                    return "b"
                if job.kind == 0:
                    return "c"
                elif job.kind == 1:
                    return "d"
                return "?"
            """,
            self.rules,
            config=ENABLED,
        )
        self.assertEqual(
            sorted(d.what for d in found),
            [
                "`Job.kind` is an `int` used only as a code: the project sets it to 0, 1 and"
                " only compares it for equality",
                "`Job.mode` is an `int` used only as a code: the project sets it to 0, 1 and"
                " only compares it for equality",
            ],
        )


class StatesEdgeTest(CoverageTestCase):
    rules = _rules("SUM010", "SUM012")

    def test_sum010_and_sum012_edges(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            def negated(dry_run: bool, force: bool) -> None:
                if not dry_run and force:  # E: SUM010
                    raise ValueError("force needs a dry run first")

            def either(a: bool, b: bool, c: bool) -> None:
                if (a or b) and c:
                    raise ValueError("no")

            def counted(a: bool, n: int) -> None:
                if a and n > 3:
                    raise ValueError("no")

            def typed_out(a: bool, b: bool) -> None:
                if a is None and b:
                    raise ValueError("no")

            @dataclass(frozen=True)
            class Order:
                status: str

            def load(payload: dict[str, str]) -> Order:
                return Order(status=payload["status"])

            def once(order: Order) -> int:
                if order.status == "open":
                    return 1
                return 0

            def chain(order: Order) -> int:
                if order.status == "open":  # E: SUM012
                    return 1
                elif order.status == "paid":
                    return 2
                return 0
            """
        )
