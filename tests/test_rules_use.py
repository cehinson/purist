import unittest

from strictpy.config.model import Zone
from strictpy.syntax.rules import use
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
