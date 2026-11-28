import unittest
from typing import Final

from strictpy.config.model import Config, Zone
from strictpy.syntax.rules import di
from tests.support import RuleTestCase

SERVICES: Final = """
import sqlite3
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Protocol

class OrderRepo(Protocol):
    def get(self, order_id: int) -> int: ...

class PostgresOrderRepo:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, order_id: int) -> int:
        return order_id

    def __enter__(self) -> "PostgresOrderRepo":
        return self

    def __exit__(self, *args: object) -> None:
        self.connection.close()

class Clock(ABC):
    @abstractmethod
    def now(self) -> float: ...

class SystemClock(Clock):
    def now(self) -> float:
        return 0.0

class Node:
    def __init__(self, value: int, after: "Node | None" = None) -> None:
        self.value = value
        self.after = after

@dataclass(frozen=True)
class Order:
    total: int

class _Accumulator:
    def __init__(self, repo: OrderRepo) -> None:
        self.repo = repo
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
        self.clock = SystemClock()  # E: DI001

def report(connection: sqlite3.Connection) -> int:
    with PostgresOrderRepo(connection) as repo:
        return repo.get(1)

def handler(connection: sqlite3.Connection) -> OrderService:
    order = Order(total=1)
    helper = _Accumulator(PostgresOrderRepo(connection))  # E: DI001
    return OrderService(PostgresOrderRepo(connection))  # E: DI001, DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_stateless_and_library_holding_services_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
import asyncio
import io
import pytest

class Hasher:
    def digest(self, text: str) -> str:
        return text

class Patcher:
    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.patch = patch

class Missing:
    def __repr__(self) -> str:
        return "MISSING"

class Hub:
    def __init__(self) -> None:
        self.signal = asyncio.Event()

class Buffer:
    def __init__(self) -> None:
        self.out = io.StringIO()

def build(patch: pytest.MonkeyPatch) -> None:
    print(Hasher(), Patcher(patch), Missing())  # E: DI001, DI001
    print(Hub(), Buffer())  # E: DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_data_classes_with_methods_not_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
from http.cookiejar import CookieJar

class Cookies:
    def __init__(self) -> None:
        self.jar = CookieJar()

    def names(self) -> list[str]:
        return [cookie.name for cookie in self.jar]

def jar() -> Cookies:
    return Cookies()

class Table:
    def __init__(self) -> None:
        self.rows: list[Node] = []

    def add(self, node: Node) -> None:
        self.rows.append(node)

def build() -> Table:
    table = Table()
    table.add(Node(1, Node(2)))
    return table
""",
            zone=Zone.SHELL,
        )

    def test_di001_class_with_unresolved_base_not_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
from not_installed import Form  # type: ignore[import-not-found]

class LoginForm(Form):
    def __init__(self, repo: OrderRepo) -> None:
        self.repo = repo

def login(repo: OrderRepo) -> LoginForm:
    return LoginForm(repo)
""",
            zone=Zone.SHELL,
        )

    def test_di001_root_and_tests_may_build_services(self) -> None:
        source = SERVICES + "\nclock = SystemClock()\n"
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
        clock: Clock,
        system: SystemClock | None,  # E: DI002
        head: Node,
        limit: int,
    ) -> None:
        self.repo = repo

class Checkout:
    def __init__(self, orders: OrderService) -> None:  # E: DI002
        self.orders = orders

class LegacyClock(Clock):
    def __init__(self, repo):
        self.repo = repo

    def now(self) -> float:
        return 0.0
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
def checkout(order: Order, clock: Clock, now: float, head: Node) -> int:  # E: DI003
    return order.total
""",
            config=config,
        )


if __name__ == "__main__":
    unittest.main()
