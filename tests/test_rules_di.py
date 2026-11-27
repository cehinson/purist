import unittest
from typing import Final

from strictpy.config.model import Config, Zone
from strictpy.syntax.rules import di
from tests.support import RuleTestCase

SERVICES: Final = """
from dataclasses import dataclass
from typing import Protocol

class OrderRepo(Protocol):
    def get(self, order_id: int) -> int: ...

class PostgresOrderRepo:
    def get(self, order_id: int) -> int:
        return order_id

class Clock:
    def now(self) -> float:
        return 0.0

@dataclass(frozen=True)
class Order:
    total: int

class _Accumulator:
    def __init__(self) -> None:
        self.total = 0
"""


class Di001Test(RuleTestCase):
    rules = di.RULES

    def test_di001_building_services_outside_root_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
class OrderService:
    def __init__(self, repo: OrderRepo) -> None:
        self.repo = repo
        self.clock = Clock()  # E: DI001

def handler() -> OrderService:
    order = Order(total=1)
    helper = _Accumulator()
    return OrderService(PostgresOrderRepo())  # E: DI001, DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_root_and_tests_may_build_services(self) -> None:
        source = SERVICES + "\nrepo = PostgresOrderRepo()\n"
        self.assert_typed_marks(source, zone=Zone.ROOT)
        self.assert_typed_marks(source, zone=Zone.SHELL, is_test=True)


class Di002Test(RuleTestCase):
    rules = di.RULES

    def test_di002_concrete_dependencies_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
class OrderService:
    def __init__(
        self,
        repo: PostgresOrderRepo,  # E: DI002
        fallback: OrderRepo,
        clock: Clock | None,  # E: DI002
        limit: int,
    ) -> None:
        self.repo = repo
""",
            zone=Zone.SHELL,
        )


class Di003Test(RuleTestCase):
    rules = di.RULES

    def test_di003_services_in_core_signatures_reported(self) -> None:
        config = Config(core=("app.domain",), composition_root=("app.main",))
        self.assert_typed_marks(
            SERVICES
            + """
def checkout(order: Order, clock: Clock, now: float) -> int:  # E: DI003
    return order.total
""",
            config=config,
        )


if __name__ == "__main__":
    unittest.main()
