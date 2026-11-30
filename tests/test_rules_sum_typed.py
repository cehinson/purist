import dataclasses
import unittest
from typing import Final

from strictpy.config.model import ProjectKind, Zone
from strictpy.syntax.rules import sumtypes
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


if __name__ == "__main__":
    unittest.main()
