import unittest

from purist.config.model import Zone
from purist.syntax.rules import use
from tests.support import RuleTestCase


class Use001Test(RuleTestCase):
    rules = tuple(rule for rule in use.RULES if rule.meta.id == "USE001")

    def test_use001_dropped_pure_results_reported(self) -> None:
        self.assert_typed_marks(
            """
            import dataclasses
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Order:
                total: int

                def with_total(self, total: int) -> "Order":
                    return dataclasses.replace(self, total=total)

            def clean(name: str, order: Order, rows: tuple[int, ...]) -> str:
                name.strip()  # E: USE001
                order.with_total(3)  # E: USE001
                sorted(rows)  # E: USE001
                name.upper
                return name

            def kept(name: str, order: Order) -> Order:
                name = name.strip()
                return order.with_total(len(name))

            name: str = "x"
            name.lower()  # E: USE001
            """,
            zone=Zone.SHELL,
        )

    def test_use001_calls_run_for_what_they_do_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import math
            from collections import deque
            from collections.abc import Iterator

            def check(value: str) -> None:
                if not value:
                    raise ValueError(value)

            def save(row: int) -> int:
                print(row)
                return row

            class Builder:
                def __init__(self) -> None:
                    self.parts: list[str] = []

                def add(self, part: str) -> "Builder":
                    self.parts.append(part)
                    return self

                def named(self, part: str) -> "Builder":
                    self.parts = [part]
                    return self

            def consume(iterator):  # type: ignore[no-untyped-def]
                deque(iterator, maxlen=0)

            def drain(lines: Iterator[str]) -> None:
                deque(lines, maxlen=0)

            def run(text: str, rows: list[int], lines: Iterator[str], b: Builder) -> None:
                check(text)
                save(1)
                rows.copy()
                rows.append(1)
                next(lines)
                list(map(save, rows))
                tuple(save(r) for r in rows)
                b.named("x")
                math.floor(1.5)  # E: USE001
                try:
                    int(text)
                except ValueError:
                    pass
                try:
                    if text:
                        float(text)
                except ValueError:
                    pass
                try:
                    pass
                finally:
                    math.ceil(1.5)  # E: USE001
            """,
            zone=Zone.SHELL,
        )

    def test_use001_calls_given_a_function_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import re

            def run(text: str, found: list[str]) -> None:
                def record(m: re.Match[str]) -> str:
                    found.append(m.group(0))
                    return ""

                re.sub("a", record, text)
                re.sub("a", lambda m: "", text)
                re.sub("a", "b", text)  # E: USE001

                def later() -> None:
                    try:
                        pass
                    except ValueError:
                        re.sub("a", "b", text)  # E: USE001
            """,
            zone=Zone.SHELL,
        )

    def test_use001_decorators_count_as_part_of_the_call(self) -> None:
        self.assert_typed_marks(
            """
            import functools
            import time
            from collections.abc import Callable

            Fn = Callable[[int], int]
            ROUTES: dict[str, Fn] = {}

            def slow[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
                @functools.wraps(fn)
                def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
                    time.sleep(1)
                    return fn(*args, **kwargs)

                return wrapper

            def times(n: int) -> Callable[[Fn], Fn]:
                def decorate(fn: Fn) -> Fn:
                    def wrapper(x: int) -> int:
                        time.sleep(n)
                        return fn(x)

                    return wrapper

                return decorate

            def route(path: str) -> Callable[[Fn], Fn]:
                def decorate(fn: Fn) -> Fn:
                    ROUTES[path] = fn
                    return fn

                return decorate

            def same[F](fn: F) -> F:
                return fn

            @slow
            def double(x: int) -> int:
                return x * 2

            @times(2)
            def triple(x: int) -> int:
                return x * 3

            @route("/square")
            def square(x: int) -> int:
                return x * x

            @same
            def cube(x: int) -> int:
                return x * x * x

            @functools.cache
            def half(x: int) -> int:
                return x // 2

            class Box:
                @property
                def size(self) -> int:
                    return 1

                @size.setter
                def size(self, value: int) -> None:
                    pass

                @staticmethod
                def unit() -> int:
                    return 1

                @functools.cache
                def area(self) -> int:
                    return 1

            class Retry:
                def __init__(self, times: int) -> None:
                    self.times = times

                def __call__(self, fn: Fn) -> Fn:
                    return fn

            @Retry(3)
            def quarter(x: int) -> int:
                return x // 4

            @(lambda fn: fn)
            def fifth(x: int) -> int:
                return x // 5

            def run(box: Box) -> None:
                double(1)
                triple(1)
                square(1)  # E: USE001
                cube(1)  # E: USE001
                half(1)  # E: USE001
                Box.unit()  # E: USE001
                box.area()  # a cached method: purist can't tell which
                quarter(1)  # E: USE001
                fifth(1)  # a decorator with no name isn't followed
            """,
            zone=Zone.SHELL,
        )

    def test_use001_values_class_methods_and_unknowns(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from typing import Any

            @dataclass(frozen=True)
            class Money:
                cents: int

                def add(self, other: "Money") -> "Money":
                    return Money(self.cents + other.cents)

                @classmethod
                def zero(cls) -> "Money":
                    return cls(0)

            @dataclass(frozen=True)
            class Ok:
                value: int

            @dataclass(frozen=True)
            class Failed:
                reason: str

            def parse(text: str) -> Ok | Failed:
                return Failed(text)

            def run(money: Money, anything: Any) -> None:
                money.add(money)  # E: USE001
                Money.zero()  # E: USE001
                anything.strip()
                parse("1")
            """,
            zone=Zone.SHELL,
        )

    def test_use001_calls_that_change_or_check_something_not_reported(self) -> None:
        self.assert_typed_marks(
            """
            import functools
            from collections import deque
            from collections.abc import Callable

            REGISTRY: dict[str, int] = {}

            class Node:
                def __init__(self, value: int) -> None:
                    self.value = value
                    self.left: "Node | None" = None

            def insert(root: Node, value: int) -> Node:
                root.left = Node(value)
                return root

            def grow(root: Node, value: int) -> Node:
                return insert(root, value)

            def validated(text: str) -> str:
                if not text:
                    raise ValueError(text)
                return text

            def checked(text: str) -> str:
                return validated(text).strip()

            def register(name: str) -> int:
                REGISTRY[name] = len(REGISTRY)
                return REGISTRY[name]

            def plain(name: str) -> str:
                return name.title()

            class Marker:
                pass

            class Tree:
                def __init__(self) -> None:
                    self.name = ""

                def relabel(self) -> None:
                    self.name = "x"

                def shown(self) -> str:
                    return self.name

            def touch(tree: Tree) -> Tree:
                tree.relabel()
                return tree

            def ensure(text: str) -> str:
                assert text
                return text

            def counted() -> int:
                global CALLS
                CALLS = 1
                return CALLS

            def built(value: int) -> int:
                box = Node(value)
                box.value = 2
                items: list[int] = []
                items.append(box.value)
                return sum(items)

            def run(
                root: Node, tree: Tree, samples: deque[int], wrapper: Callable[[], None]
            ) -> None:
                grow(root, 1)
                validated("x")
                checked("x")
                register("x")
                Node(1)
                Marker()
                touch(tree)
                show = tree.shown
                show()
                ensure("x")
                counted()
                built(1)  # E: USE001
                take = samples.popleft
                take()
                functools.update_wrapper(wrapper, run)
                error = ValueError("x")
                error.with_traceback(None)
                plain("x")  # E: USE001
                map(plain, ("a", "b"))  # E: USE001
            """,
            zone=Zone.SHELL,
        )

    def test_use001_tests_not_checked(self) -> None:
        self.assert_typed_marks("name: str = 'x'\nname.strip()\n", zone=Zone.SHELL, is_test=True)


class Use002Test(RuleTestCase):
    rules = tuple(rule for rule in use.RULES if rule.meta.id == "USE002")

    def test_use002_dropped_outcomes_reported(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Withdrawn:
                left: int

            @dataclass(frozen=True)
            class Insufficient:
                short: int

            type Outcome = Withdrawn | Insufficient

            def withdraw(balance: int, amount: int) -> Outcome:
                if amount > balance:
                    return Insufficient(amount - balance)
                return Withdrawn(balance - amount)

            async def withdraw_later(balance: int) -> Withdrawn | Insufficient | None:
                return None

            def find(key: str) -> Withdrawn | None:
                return None

            def label(key: str) -> Withdrawn | str:
                return key

            def pair(key: str) -> Withdrawn | tuple[int, int]:
                return (1, 2)

            async def run(seen: dict[str, Outcome]) -> None:
                withdraw(1, 2)  # E: USE002
                seen.setdefault("k", Withdrawn(1))
                seen.get("k")
                await withdraw_later(1)  # E: USE002
                find("k")
                label("k")
                pair("k")
                _ = withdraw(1, 2)
                match withdraw(3, 1):
                    case Withdrawn(left=left):
                        print(left)
                    case Insufficient():
                        pass
            """,
            zone=Zone.SHELL,
        )

    def test_use002_message_names_the_outcomes(self) -> None:
        found = self._what(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Ok:
                value: int

            @dataclass(frozen=True)
            class Failed:
                reason: str

            def parse(text: str) -> Ok | Failed:
                return Failed(text)

            def run() -> None:
                parse("1")
            """
        )
        self.assertEqual(found, ["the outcome of `parse(...)` (`Ok | Failed`) is dropped"])

    def _what(self, source: str) -> list[str]:
        from tests.support import run_typed  # noqa: PLC0415

        return [d.what for d in run_typed(source, self.rules, zone=Zone.SHELL)]


if __name__ == "__main__":
    unittest.main()
