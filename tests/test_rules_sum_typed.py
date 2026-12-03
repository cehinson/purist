import dataclasses
import unittest
from typing import Final

from purist.config.model import ProjectKind, Zone
from purist.syntax.rules import sumtypes
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed

TYPED: Final = tuple(rule for rule in sumtypes.RULES if rule.meta.id != "SUM004")

SHAPES: Final = """
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, assert_never

class Status(Enum):
    ACTIVE = 1
    SUSPENDED = 2

@dataclass(frozen=True)
class Circle:
    radius: float

@dataclass(frozen=True)
class Square:
    side: float

type Shape = Circle | Square

class Drawable(Protocol):
    def draw(self) -> None: ...
"""


class Sum001Test(RuleTestCase):
    rules = TYPED

    def test_sum001_catch_all_on_closed_subject_reported(self) -> None:
        self.assert_typed_marks(
            SHAPES
            + """
def label(status: Status) -> str:
    match status:
        case Status.ACTIVE:
            return "on"
        case _:  # E: SUM001
            return "off"

def area(shape: Shape) -> float:
    match shape:
        case Circle(radius=r):
            return r * r
        case other:  # E: SUM001
            return 0.0

def exhaustive(status: Status) -> str:
    match status:
        case Status.ACTIVE:
            return "on"
        case Status.SUSPENDED:
            return "off"
        case _:
            assert_never(status)

def open_subject(value: int) -> str:
    match value:
        case 1:
            return "one"
        case _:
            return "many"
""",
            zone=Zone.SHELL,
        )

    def test_sum001_library_classes_are_open_unless_final(self) -> None:
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_typed_marks(
            SHAPES
            + """
from typing import final

@final
class Point:
    pass

def label(status: Status) -> str:
    match status:
        case Status.ACTIVE:
            return "on"
        case _:  # E: SUM001
            return "off"

def area(shape: Shape) -> float:
    match shape:
        case Circle(radius=r):
            return r * r
        case other:
            return 0.0

def origin(point: Point | None) -> bool:
    match point:
        case None:
            return False
        case _:  # E: SUM001
            return True
""",
            zone=Zone.SHELL,
            config=library,
        )


class Sum002Test(RuleTestCase):
    rules = TYPED

    def test_sum002_if_chain_on_closed_type_reported(self) -> None:
        self.assert_typed_marks(
            SHAPES
            + """
def area(shape: Shape) -> float:
    if isinstance(shape, Circle):  # E: SUM002
        return shape.radius
    elif isinstance(shape, Square):
        return shape.side
    return 0.0

def label(status: Status) -> str:
    if status is Status.ACTIVE:  # E: SUM002
        return "on"
    elif status == Status.SUSPENDED:
        return "off"
    return "?"

def single(status: Status) -> bool:
    if status is Status.ACTIVE:
        return True
    return False

def open_type(value: int) -> str:
    if value == 1:
        return "one"
    elif value == 2:
        return "two"
    return "many"

class Node:
    def __init__(self, after: "Node | None") -> None:
        self.after = after

def position(node: Node, head: Node, tail: Node) -> str:
    if node == head:
        return "head"
    elif node == tail:
        return "tail"
    return "middle"

from typing import Literal

FAST: Literal["fast"] = "fast"

def speed(mode: Literal["fast", "slow"]) -> int:
    if mode == FAST:  # E: SUM002
        return 1
    elif mode == "slow":
        return 2
    return 0

def same(a: bool | None, b: bool | None) -> str:
    if a == b:
        return "same"
    elif a is None:
        return "unset"
    return "different"

def flag(on: bool) -> str:
    if on == True:  # E: SUM002
        return "on"
    elif on == False:
        return "off"
    return "?"
""",
            zone=Zone.SHELL,
        )

    def test_sum002_message_shows_the_literal_values(self) -> None:
        source = (
            "from typing import Literal\n"
            "def code(kind: Literal['a', 'b', 'c', 'd', 'e'] | None) -> int:\n"
            "    if kind == 'a':\n        return 1\n"
            "    elif kind == 'b':\n        return 2\n"
            "    return 0\n"
            "def one(kind: Literal['a']) -> int:\n"
            "    if kind == 'a':\n        return 1\n"
            "    elif kind is None:\n        return 2\n"
            "    return 0\n"
        )
        found = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            [d.what.rpartition(" of closed type ")[2] for d in found],
            ["`Literal['a', 'b', 'c', and 2 more] | None`", "`Literal['a']`"],
        )


OUTCOMES: Final = """
from dataclasses import dataclass

@dataclass(frozen=True)
class Paid:
    amount: int

@dataclass(frozen=True)
class Declined:
    reason: str

@dataclass(frozen=True)
class Expired:
    pass

type Outcome = Paid | Declined | Expired
"""


class Sum002IsinstanceTest(RuleTestCase):
    rules = TYPED

    def test_sum002_isinstance_deciding_a_branch_reported(self) -> None:
        self.assert_typed_marks(
            OUTCOMES
            + """
def guard(outcome: Outcome) -> int:
    if isinstance(outcome, Declined):  # E: SUM002
        return 0
    return 1

def negated(outcome: Outcome) -> int:
    if not isinstance(outcome, Paid):  # E: SUM002
        return 0
    return outcome.amount

def inside_and(outcome: Outcome, on: bool) -> int:
    if on and isinstance(outcome, Paid):  # E: SUM002
        return outcome.amount
    return 0

def ternary(outcome: Outcome) -> int:
    return outcome.amount if isinstance(outcome, Paid) else 0  # E: SUM002

def computed(outcome: Outcome) -> int:
    return outcome.amount if isinstance(outcome, Paid) else len(str(outcome))  # E: SUM002

def bare(outcome: Outcome) -> None:
    if not isinstance(outcome, Paid):  # E: SUM002
        return
    print(outcome.amount)

def longer(outcome: Outcome) -> int:
    if not isinstance(outcome, Paid):  # E: SUM002
        print(outcome)
        return 0
    return outcome.amount

def either(outcome: Outcome) -> int:
    if isinstance(outcome, (Paid, Declined)):  # E: SUM002
        return 1
    return 0

def loop(outcome: Outcome) -> None:
    while isinstance(outcome, Declined):  # E: SUM002
        break

def two(result: Paid | Declined) -> int:
    if isinstance(result, Declined):  # E: SUM002
        return 0
    return result.amount
""",
            zone=Zone.SHELL,
        )

    def test_sum002_isinstance_not_deciding_a_branch_ignored(self) -> None:
        self.assert_typed_marks(
            OUTCOMES
            + """
def checks(outcome: Outcome, outcomes: list[Outcome], value: int | str) -> bool:
    assert isinstance(outcome, Paid)
    paid = [o for o in outcomes if isinstance(o, Paid)]
    if isinstance(value, int):
        return bool(paid)
    if -isinstance(outcome, Paid):
        return False
    return isinstance(outcome, Declined)

def matched(outcome: Outcome) -> int:
    match outcome:
        case Paid(amount=amount):
            return amount
        case Declined() | Expired():
            return 0
""",
            zone=Zone.SHELL,
        )

    def test_sum002_isinstance_against_a_class_chosen_at_run_time_ignored(self) -> None:
        self.assert_typed_marks(
            OUTCOMES
            + """
def expect[P: Paid | Declined](outcome: Outcome, kind: type[P]) -> P:
    if not isinstance(outcome, kind):
        raise AssertionError(kind)
    return outcome

def expected(outcome: Outcome, kind: type[Paid | Declined]) -> bool:
    if isinstance(outcome, kind):
        return True
    if isinstance(outcome, Paid):  # E: SUM002
        return False
    return True
""",
            zone=Zone.SHELL,
        )

    def test_sum002_isinstance_chain_reported_once(self) -> None:
        self.assert_typed_marks(
            OUTCOMES
            + """
def chain(outcome: Outcome) -> int:
    if isinstance(outcome, Paid):  # E: SUM002
        return 1
    elif isinstance(outcome, Declined):
        return 2
    return 3
""",
            zone=Zone.SHELL,
        )

    def test_sum002_guard_names_the_variants_that_continue(self) -> None:
        source = (
            OUTCOMES + "def guard(outcome: Outcome) -> int:\n"
            "    if isinstance(outcome, Declined):\n        raise ValueError\n"
            "    print(outcome)\n"
            "    return 1\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what,
            "`isinstance` on `outcome` of closed type `Outcome`; "
            "`Paid` and `Expired` continue past it",
        )

    def test_sum002_picking_suggests_a_helper(self) -> None:
        source = (
            OUTCOMES + "def amount(outcome: Outcome) -> int:\n"
            "    if not isinstance(outcome, Paid):\n        return 0\n"
            "    return outcome.amount\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what,
            "`isinstance` picks `Paid` out of `Outcome`; the other 2 variants share one default",
        )
        self.assertIn("def as_paid(value: Outcome) -> Paid | None", found.fix)

    def test_sum002_picking_names_the_existing_helper(self) -> None:
        source = (
            OUTCOMES
            + """
def as_paid(outcome: Outcome) -> Paid | None:
    match outcome:
        case Paid():
            return outcome
        case Declined() | Expired():
            return None

def amount(outcome: Outcome) -> int:
    if not isinstance(outcome, Paid):
        return 0
    return outcome.amount

def maybe(outcome: Outcome) -> Outcome | None:
    return outcome
"""
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertIn("use `as_paid(...)` from `", found.fix)

    def test_sum002_long_union_without_alias_is_shortened(self) -> None:
        source = (
            OUTCOMES + "@dataclass(frozen=True)\nclass Refunded:\n    pass\n"
            "def check(outcome: Paid | Declined | Expired | Refunded | None) -> int:\n"
            "    if isinstance(outcome, Paid):\n        print(outcome)\n"
            "    return 1\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertIn("`Paid | Declined | Expired | ... (5 variants)`", found.what)

    def test_sum002_one_other_variant_is_a_guard_not_a_pick(self) -> None:
        source = (
            OUTCOMES + "def amount(result: Paid | Declined) -> int:\n"
            "    if not isinstance(result, Paid):\n        return 0\n"
            "    return result.amount\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertTrue(found.what.startswith("`isinstance` on `result`"), found.what)


class Sum003Test(RuleTestCase):
    rules = TYPED

    def test_sum003_class_patterns_on_open_protocol_reported(self) -> None:
        self.assert_typed_marks(
            SHAPES
            + """
def describe(item: Drawable) -> str:
    match item:  # E: SUM003
        case Circle():
            return "circle"
        case _:
            return "other"

def fine(shape: Shape) -> str:
    match shape:
        case Circle():
            return "circle"
        case Square():
            return "square"
""",
        )


class Sum005Test(RuleTestCase):
    rules = tuple(rule for rule in sumtypes.RULES if rule.meta.id == "SUM005")

    def test_sum005_closed_match_missing_a_variant_reported(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from enum import Enum

            class Status(Enum):
                ACTIVE = 1
                SUSPENDED = 2

            @dataclass(frozen=True)
            class Ok:
                value: int

            @dataclass(frozen=True)
            class Failed:
                reason: str

            def label(status: Status, result: Ok | Failed, text: str) -> str:
                match text:
                    case "a":
                        return "a"
                match status:  # E: SUM005
                    case Status.ACTIVE:
                        return "on"
                match result:  # E: SUM005
                    case Ok():
                        return "ok"
                match result:
                    case Ok():
                        return "ok"
                    case Failed():
                        return "failed"
            """,
        )

    def test_sum005_match_on_one_class_ignored(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Callable
            from typing import Literal

            def check(dec: Callable[[type], type], flag: bool, mode: Literal["a"]) -> int:
                @dec
                class C:
                    a: int

                match C():
                    case C(a):
                        return a
                match flag:  # E: SUM005
                    case True:
                        return 1
                match mode:
                    case "a":
                        return 2
            """,
        )


if __name__ == "__main__":
    unittest.main()
