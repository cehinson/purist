import dataclasses
import unittest
from typing import Final

from purist.config.model import ProjectKind, Zone
from purist.syntax.rules import imm
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed

TYPED: Final = tuple(rule for rule in imm.RULES if rule.meta.id in {"IMM003", "IMM004", "IMM005"})
CLASS_ATTRIBUTES: Final = tuple(r for r in imm.RULES if r.meta.id == "IMM006")


class Imm003Test(RuleTestCase):
    rules = TYPED

    def test_imm003_mutable_fields_in_frozen_records_reported(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from typing import NamedTuple

            @dataclass(frozen=True)
            class Tag:
                name: str

            @dataclass(frozen=True)
            class Report:
                title: str
                rows: tuple[list[int], ...]  # E: IMM003
                tags: tuple[Tag, ...]
                lookup: dict[str, int]  # E: IMM003

            class Point(NamedTuple):
                x: int
                history: list[int]  # E: IMM003

            class Repo:
                def get(self) -> int:
                    return 1

            @dataclass(frozen=True)
            class Services:
                repo: Repo
                fallback: Repo | None
            """,
            zone=Zone.SHELL,
        )


class Imm004And005Test(RuleTestCase):
    rules = TYPED

    def test_imm004_imm005_core_signatures_reported(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Order:
                total: int

                def items(self) -> tuple[int, ...]:
                    return ()

                def __iter__(self) -> Iterator[int]:
                    return iter(())

            def tags(names: Sequence[str]) -> list[str]:  # E: IMM004
                return list(names)

            def stream(xs: tuple[int, ...]) -> Iterator[int]:
                yield from xs

            def batches(xs: tuple[int, ...]) -> Iterator[list[int]]:  # E: IMM004
                yield list(xs)

            def counted(xs: tuple[int, ...]) -> Generator[int, None, list[int]]:  # E: IMM004
                yield from xs
                return list(xs)

            def pairs(xs: tuple[int, ...]) -> Generator[tuple[int, int], None, int]:
                for x in xs:
                    yield (x, x)
                return len(xs)

            def keys(xs: tuple[str, ...]) -> Iterable[str]:  # E: IMM004
                return iter(xs)

            def untyped(xs: tuple[str, ...]) -> Iterator:  # type: ignore[type-arg]
                return iter(xs)

            def total(items: list[int], prices: Mapping[str, int]) -> int:  # E: IMM005
                return sum(items)

            def nested(rows: Sequence[list[int]]) -> int:  # E: IMM005
                return len(rows)

            def fine(order: Order, key: str | None, *values: int) -> tuple[int, ...]:
                return values

            def parse(value: object) -> int:
                return 0

            def build[T](kind: type[T]) -> int:
                return 0

            @dataclass(frozen=True)
            class Money:
                cents: int

                def __eq__(self, other: object) -> bool:
                    return isinstance(other, Money) and other.cents == self.cents

                def __contains__(self, items: list[int]) -> bool:
                    return False
            """,
        )

    def test_imm005_abstract_class_is_a_value_when_its_subclasses_are(self) -> None:
        self.assert_typed_marks(
            """
            from abc import ABC, abstractmethod
            from dataclasses import dataclass
            from typing import ClassVar, Final

            class Shape(ABC):
                kind: ClassVar[str]
                SIDES: Final = 0

                @abstractmethod
                def area(self) -> float: ...

                def double(self) -> float:
                    return 2 * self.area()

            @dataclass(frozen=True)
            class Square(Shape):
                side: float

                def area(self) -> float:
                    return self.side**2

            class Counter(ABC):
                def __init__(self) -> None:
                    self.count = 0

                @abstractmethod
                def step(self) -> None: ...

            def area(shape: Shape) -> float:
                return shape.area()

            def step(counter: Counter) -> None:  # E: IMM005
                counter.step()
            """,
        )

    def test_imm005_abstract_class_with_a_mutable_subclass_is_mutable(self) -> None:
        source = """
            from abc import ABC, abstractmethod

            class Shape(ABC):
                @abstractmethod
                def area(self) -> float: ...

            class Grid(Shape):
                def __init__(self) -> None:
                    self.cells: list[int] = []

                def area(self) -> float:
                    return 0.0

            def area(shape: Shape) -> float:  # E: IMM005
                return shape.area()
            """
        self.assert_typed_marks(source)
        found = run_typed(source, self.rules, zone=Zone.CORE)
        self.assertIn("`Shape` has a subclass `Grid` that", found[0].what)
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_typed_marks(source.replace("  # E: IMM005", ""), config=library)
        registered = source.replace("  # E: IMM005", "") + "\n            Shape.register(int)\n"
        self.assert_typed_marks(registered)

    def test_imm004_shell_is_not_checked(self) -> None:
        self.assert_typed_marks("def tags() -> list[str]:\n    return []\n", zone=Zone.SHELL)


class Imm006TypedTest(RuleTestCase):
    rules = CLASS_ATTRIBUTES

    def test_imm006_typed_class_attributes_reported(self) -> None:
        self.assert_typed_marks(
            """
            from enum import Enum
            from typing import ClassVar, Final

            def make() -> dict[str, int]:
                return {}

            class Registry:
                handlers = make()  # E: IMM006
                limit = 3  # E: IMM006
                name: Final = "registry"
                codes: ClassVar[frozenset[int]] = frozenset()  # E: IMM006

            class Color(Enum):
                RED = 1
            """,
            zone=Zone.SHELL,
        )

    def test_imm006_fields_of_an_undecorated_dataclass_subclass_not_asked_to_be_final(
        self,
    ) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Event:
                at: int

            class Opened(Event):
                by: str = "system"
                LIMIT = 3  # E: IMM006
            """,
        )

    def test_imm006_field_declarations_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import dataclasses
            from not_installed import Form, TextField  # type: ignore[import-not-found]

            class Price:
                def __get__(self, obj: object, owner: type) -> int:
                    return 1

            class LoginForm(Form):
                username = TextField("Username")

            class Product:
                price = Price()
                tags: list[str] = dataclasses.field(default_factory=list)
                limit = 3  # E: IMM006
            """,
            zone=Zone.SHELL,
        )

    def test_imm006_methods_bound_by_assignment_are_not_values(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Callable

            def _make_unop(op: str) -> Callable[["Generator", int], str]:
                def visit(self: "Generator", node: int) -> str:
                    return op + str(node)
                return visit

            class Generator:
                visit_Neg = _make_unop("-")
                visit_Pos = _make_unop("+")
                symbol = str("-")  # E: IMM006

                def visit_Not(self, node: int) -> str:
                    return "not"

                visit_Invert = visit_Not
            """,
            zone=Zone.SHELL,
        )

    def test_imm006_instance_attribute_default_is_not_asked_to_be_final(self) -> None:
        # A class attribute that is also set on an instance is that instance attribute's
        # default; `Final` would forbid setting it. Found by the type of the object set,
        # so aliases, other functions and subclasses count.
        self.assert_typed_marks(
            """
            class Retry:
                limit = 3
                count = 0
                delay = 1.0
                backoff = 2
                jitter = 0

                def __init__(self, limit: int) -> None:
                    self.limit = limit

                async def bump(self) -> None:
                    me = self
                    me.count += 1

                @staticmethod
                def slower(retry: "Retry") -> None:
                    retry.delay = 2.0

            class Patient(Retry):
                def calm(self) -> None:
                    self.backoff = 1

            def reset(retry: Retry) -> None:
                retry.jitter = 1
            """,
            zone=Zone.SHELL,
        )

    def test_imm006_attribute_set_on_the_class_or_another_object_is_reported(self) -> None:
        # Through the class it is state every instance shares. Setting `timeout` on a
        # Child makes Child's a default, and says nothing about Retry's.
        self.assert_typed_marks(
            """
            class Child:
                timeout = 0  # set on a Child below: a default

            class Retry:
                retries = 2  # E: IMM006
                timeout = 5  # E: IMM006

                def __init__(self, child: Child) -> None:
                    self.child = child
                    self.child.timeout = 1

                @classmethod
                def more(cls) -> None:
                    cls.retries = 3

            class Limits:
                cap = 10  # E: IMM006

            Limits.cap = 20
            """,
            zone=Zone.SHELL,
        )

    def test_imm006_overridden_attribute_is_not_asked_to_be_final(self) -> None:
        # mypy rejects `Final` on either side of an override.
        self.assert_typed_marks(
            """
            class Handler:
                retries = 3
                timeout = 5  # E: IMM006

                def run(self) -> None:
                    pass

            class FastHandler(Handler):
                retries = 1
            """,
            zone=Zone.SHELL,
        )


ROOT_CAUSE: Final = tuple(
    rule for rule in imm.RULES if rule.meta.id in {"IMM002", "IMM003", "IMM004", "IMM005"}
)


class RootCauseTest(RuleTestCase):
    rules = ROOT_CAUSE

    def test_types_built_on_an_unfrozen_class_reported_at_the_class_only(self) -> None:
        self.assert_typed_marks(
            """
            from collections.abc import Iterator
            from dataclasses import dataclass

            @dataclass  # E: IMM002
            class Order:
                id: int

            @dataclass(frozen=True)
            class Batch:
                orders: tuple[Order, ...]
                ids: list[int]  # E: IMM003

            @dataclass(frozen=True)
            class Wrapper:
                batch: Batch

            def first(order: Order, wrapper: Wrapper) -> Order:
                return order

            def each(batch: Batch) -> Iterator[Order]:
                yield from batch.orders

            def ids(rows: list[int]) -> list[int]:  # E: IMM004, IMM005
                return rows
            """
        )

    def test_unfrozen_class_without_imm002_still_reported_where_used(self) -> None:
        # IMM002 is off: the parameter is the only report, so it stays.
        found = run_typed(
            """
            from dataclasses import dataclass

            @dataclass
            class Order:
                id: int

            def first(order: Order) -> int:
                return order.id
            """,
            tuple(rule for rule in ROOT_CAUSE if rule.meta.id == "IMM005"),
        )
        self.assertEqual([d.rule_id for d in found], ["IMM005"])
        self.assertEqual(found[0].follows, "app.domain.mod.Order")


if __name__ == "__main__":
    unittest.main()
