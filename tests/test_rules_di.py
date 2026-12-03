import dataclasses
import unittest
from typing import Final

from purist.config.model import Config, ProjectKind, Zone
from purist.syntax.rules import di
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed

SERVICES: Final = """
import sqlite3
import time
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
        return time.time()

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

    def test_di001_value_classes_are_not_services(self) -> None:
        self.assert_typed_marks(
            """
import abc
from collections.abc import Iterable
from typing import Protocol

class BaseSpecifier(abc.ABC):
    @abc.abstractmethod
    def contains(self, version: str) -> bool: ...

class SpecifierSet(BaseSpecifier):
    def __init__(self, text: str) -> None:
        self.text = text

    def contains(self, version: str) -> bool:
        return version in self.text

class Specification:
    def is_satisfied_by(self, candidate: str) -> bool:
        raise NotImplementedError

class AndSpecification(Specification):
    def __init__(self, one: Specification, other: Specification) -> None:
        self.one = one
        self.other = other

    def is_satisfied_by(self, candidate: str) -> bool:
        return self.one.is_satisfied_by(candidate) and self.other.is_satisfied_by(candidate)

class Loader(Protocol):
    def load(self, name: str) -> str: ...

class Environment:
    def __init__(self, loader: Loader) -> None:
        self.loader = loader

class Node:
    def __init__(self, name: str) -> None:
        self.name = name
        self.environment: Environment | None = None

class Bag:
    def __init__(self, items: Iterable[str]) -> None:
        self.items = items

def parse(text: str, loader: Loader) -> tuple[object, ...]:
    either = AndSpecification(Specification(), Specification())
    return (SpecifierSet(text), either, Node(text), Bag(()), Environment(loader))  # E: DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_implementers_of_a_service_interface_are_services(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
class FrozenClock(Clock):
    def __init__(self, at: float) -> None:
        self.at = at

    def now(self) -> float:
        return self.at

class Ticker:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

class Scheduler(ABC):
    @abstractmethod
    def due(self) -> bool: ...

class ClockScheduler(Scheduler):
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def due(self) -> bool:
        return self.clock.now() > 0

class NeverScheduler(Scheduler):
    def due(self) -> bool:
        return False

class Source:
    def __init__(self, source: SystemClock | float) -> None:  # E: DI002
        self.source = source

def build() -> tuple[FrozenClock, Ticker, NeverScheduler, Source]:
    clock = FrozenClock(1.0)  # E: DI001
    return clock, Ticker(clock), NeverScheduler(), Source(1.0)  # E: DI001, DI001, DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_library_holding_services_reported_stateless_classes_not(self) -> None:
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
    print(Hasher(), Patcher(patch), Missing())  # E: DI001
    print(Hub(), Buffer())  # a shared object and a buffer: nothing to fake
""",
            zone=Zone.SHELL,
        )

    def test_di001_classes_whose_methods_do_io_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
import asyncio
import socket

class Listener:
    def __init__(self, host: str) -> None:
        self.host = host

    def listen(self) -> None:
        self._connect().close()

    def _connect(self) -> socket.socket:
        return socket.create_connection((self.host, 80))

class Journal:
    def __init__(self, path: str) -> None:
        self.lines = open(path).readlines()

class Poller:
    def __init__(self, delay: float) -> None:
        self.delay = delay

    async def wait(self) -> None:
        await asyncio.sleep(self.delay)

def fetch(path: str) -> str:
    with open(path) as file:
        return file.read()

class Page:
    def __init__(self, path: str) -> None:
        self.path = path

    def text(self) -> str:
        return fetch(self.path)

class LocalListener(Listener):
    pass

def build() -> None:
    print(Listener("db"), Journal("log"), Poller(1.0))  # E: DI001, DI001, DI001
    print(Page("a"), LocalListener("b"))  # E: DI001, DI001

class Watcher:
    def __init__(self, listener: Listener) -> None:  # E: DI002
        self.listener = listener
""",
            zone=Zone.SHELL,
        )

    def test_di001_message_says_how_the_class_does_io(self) -> None:
        source = """
import socket

class Listener:
    def __init__(self, host: str) -> None:
        self.host = host

    def listen(self) -> socket.socket:
        return self._connect()

    def _connect(self) -> socket.socket:
        return socket.create_connection((self.host, 80))

def build() -> Listener:
    return Listener("db")
"""
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what,
            "builds service `Listener` outside the composition root; it does I/O: "
            "`Listener.listen` → `Listener._connect`: calls `socket.create_connection`",
        )

    def test_di001_classes_with_effects_that_are_not_io_not_reported(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
import io
import json
import logging
import time
import warnings
from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)

class Settings:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    @classmethod
    def load(cls, path: str) -> "Settings":
        with open(path) as file:
            return cls(json.load(file))

    @staticmethod
    def default_path() -> str:
        return input("path: ")

    def describe(self) -> str:
        logger.info("described")
        warnings.warn("old", DeprecationWarning, stacklevel=2)
        return str(self.values)

    def fill(self, target: dict[str, str]) -> None:
        target.update(self.values)

    def render(self) -> str:
        out = io.StringIO()
        out.write(str(self.values))
        return out.getvalue()

    def show(self) -> None:
        print(self.values)

    def __setstate__(self, state: dict[str, str]) -> None:
        setattr(self, "values", state)

    def _repr_html_(self) -> str:
        with open("template.html") as file:
            return file.read()

    async def each(self) -> AsyncIterator[str]:
        for value in self.values:
            yield value

COUNT = 0

class Counter:
    def __init__(self) -> None:
        self.seen = 0

    def bump(self) -> None:
        global COUNT
        COUNT += 1

class Column:
    def __get__(self, instance: object, owner: type) -> int:
        return 0

class Account:
    id = Column()

    def __init__(self, name: str) -> None:
        self.name = name

    def stamp(self) -> float:
        return time.time()

def build() -> None:
    print(Settings({"a": "b"}), Counter(), Account("a"))
""",
            zone=Zone.SHELL,
        )

    def test_di001_reason_prefers_init_then_the_shortest_chain(self) -> None:
        source = """
import socket

def _dial(host: str) -> socket.socket:
    return socket.create_connection((host, 80))

class Pool:
    def __init__(self, host: str) -> None:
        self.first = _dial(host)

    def again(self) -> None:
        socket.create_connection(("db", 80))

class Client:
    def __init__(self, host: str) -> None:
        self.host = host

    def a_reconnect(self) -> socket.socket:
        return _dial(self.host)

    def b_ping(self) -> socket.socket:
        return socket.create_connection((self.host, 7))

def build() -> tuple[Pool, Client]:
    return Pool("db"), Client("db")
"""
        found = {
            d.what.split(";")[0]: d.what for d in run_typed(source, self.rules, zone=Zone.SHELL)
        }
        self.assertTrue(
            found["builds service `Pool` outside the composition root"].endswith(
                "it does I/O: `Pool.__init__` → `_dial`: calls `socket.create_connection`"
            )
        )
        self.assertTrue(
            found["builds service `Client` outside the composition root"].endswith(
                "it does I/O: `Client.b_ping`: calls `socket.create_connection`"
            )
        )

    def test_di001_protocol_beside_plain_data_is_a_value(self) -> None:
        self.assert_typed_marks(
            SERVICES
            + """
class Renderable(Protocol):
    def render(self) -> str: ...

class Panel:
    def __init__(self, content: Renderable | str) -> None:
        self.content = content

class Service:
    def __init__(self, repo: OrderRepo) -> None:
        self.repo = repo

class Either:
    def __init__(self, repo: OrderRepo | PostgresOrderRepo) -> None:  # E: DI002
        self.repo = repo

def build(repo: OrderRepo) -> None:
    print(Panel("x"), Service(repo), Either(repo))  # E: DI001, DI001
""",
            zone=Zone.SHELL,
        )

    def test_di001_shared_objects_are_not_evidence_of_a_service(self) -> None:
        source = (
            SERVICES
            + """
import asyncio
import threading

class Gate:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._redeemed = False

    def redeem(self) -> bool:
        with self._lock:
            done, self._redeemed = self._redeemed, True
        return not done

class Signal:
    def __init__(self) -> None:
        self._wake = asyncio.Event()

    async def wait(self) -> None:
        await self._wake.wait()

class Guarded:
    def __init__(self, repo: PostgresOrderRepo) -> None:
        self._lock = threading.Lock()
        self.repo = repo

def build(repo: PostgresOrderRepo) -> None:
    print(Gate(), Signal(), Guarded(repo))
"""
        )
        (found,) = (
            d for d in run_typed(source, self.rules, zone=Zone.SHELL) if d.rule_id == "DI001"
        )
        self.assertEqual(
            found.what,
            "builds service `Guarded` outside the composition root; "
            "it holds `repo`, a service `PostgresOrderRepo`",
        )

    def test_di001_message_says_what_the_service_holds_or_implements(self) -> None:
        source = (
            SERVICES
            + """
class Service:
    def __init__(self, repo: OrderRepo) -> None:
        self.repo = repo

class Reader:
    def __init__(self, repo: PostgresOrderRepo) -> None:
        self.repo = repo

class FrozenClock(Clock):
    def now(self) -> float:
        return 0.0

def build(repo: OrderRepo, postgres: PostgresOrderRepo) -> None:
    print(Service(repo), Reader(postgres), FrozenClock(), SystemClock())
"""
        )
        found = {
            d.what.split(";")[0]: d.what.split("; ")[1]
            for d in run_typed(source, self.rules, zone=Zone.SHELL)
            if d.rule_id == "DI001"
        }
        self.assertEqual(
            found,
            {
                "builds service `Service` outside the composition root": (
                    "it holds `repo`, typed as Protocol `OrderRepo`"
                ),
                "builds service `Reader` outside the composition root": (
                    "it holds `repo`, a service `PostgresOrderRepo`"
                ),
                "builds service `FrozenClock` outside the composition root": (
                    "it implements `Clock`, as services do"
                ),
                "builds service `SystemClock` outside the composition root": (
                    "it does I/O: `SystemClock.now`: calls `time.time`"
                ),
            },
        )

    def test_di001_reason_is_a_shortest_chain_whatever_the_order(self) -> None:
        source = """
import socket

def connect() -> socket.socket:
    return socket.create_connection(("db", 80))

def ping() -> socket.socket:
    return socket.create_connection(("db", 7))

def reconnect() -> socket.socket:
    return connect()

class Monitor:
    def __init__(self, name: str) -> None:
        self.name = name

    def check(self) -> None:
        reconnect()
        ping()

def build() -> Monitor:
    return Monitor("db")
"""
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertTrue(
            found.what.endswith("`Monitor.check` → `ping`: calls `socket.create_connection`"),
            found.what,
        )

    def test_di001_io_modules_adds_the_projects_io_libraries(self) -> None:
        source = """
import xmlrpc.client

class Ledger:
    def __init__(self, url: str) -> None:
        self.url = url

    def balance(self) -> object:
        return xmlrpc.client.ServerProxy(self.url)

def build() -> Ledger:
    return Ledger("http://ledger")  # {mark}
"""
        self.assert_typed_marks(source.format(mark="data"), zone=Zone.SHELL)
        listed = dataclasses.replace(DEFAULT_CONFIG, io_modules=frozenset({"xmlrpc.client"}))
        self.assert_typed_marks(source.format(mark="E: DI001"), zone=Zone.SHELL, config=listed)

    def test_di001_checking_an_io_library_itself_its_calls_are_not_io(self) -> None:
        self.assert_typed_marks(
            """
def default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80

class URL:
    def __init__(self, scheme: str) -> None:
        self.scheme = scheme

    def port(self) -> int:
        return default_port(self.scheme)

def build() -> URL:
    return URL("https")
""",
            zone=Zone.SHELL,
            module="httpx._urls",
        )

    def test_di001_pure_functions_may_use_the_public_name(self) -> None:
        source = """
import socket

class Port:
    def __init__(self, number: int) -> None:
        self.number = number

    def network_order(self) -> int:
        return socket.htons(self.number)

def build() -> Port:
    return Port(80)  # {mark}
"""
        self.assert_typed_marks(source.format(mark="E: DI001"), zone=Zone.SHELL)
        listed = dataclasses.replace(DEFAULT_CONFIG, pure_functions=("socket.htons",))
        self.assert_typed_marks(source.format(mark="pure"), zone=Zone.SHELL, config=listed)

    def test_di001_calls_listed_as_pure_are_not_io(self) -> None:
        self.assert_typed_marks(
            """
import time

class Moment:
    def __init__(self, value: time.struct_time) -> None:
        self.value = value

    def year(self) -> str:
        return time.strftime("%Y", self.value)

def build(value: time.struct_time) -> Moment:
    return Moment(value)
""",
            zone=Zone.SHELL,
            config=Config(pure_functions=("time.strftime",)),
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

    def template(self) -> str:
        with open("login.html") as file:
            return file.read()

def login(repo: OrderRepo) -> LoginForm:
    return LoginForm(repo)
""",
            zone=Zone.SHELL,
        )

    def test_di001_library_builds_its_own_objects_outside_core(self) -> None:
        library = Config(core=("app.domain",), kernel=("app.numerics",), kind=ProjectKind.LIBRARY)
        source = SERVICES + "\nclock = SystemClock()  # {mark}\n"
        self.assert_typed_marks(source.format(mark="ok"), zone=Zone.SHELL, config=library)
        self.assert_typed_marks(source.format(mark="E: DI001"), zone=Zone.CORE, config=library)

    def test_di002_library_wires_its_own_classes_outside_core(self) -> None:
        source = (
            SERVICES
            + """
class Capture:
    def __init__(self, repo: PostgresOrderRepo) -> None:  # {mark}
        self.repo = repo
"""
        )
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_typed_marks(source.format(mark="E: DI002"), zone=Zone.SHELL)
        self.assert_typed_marks(source.format(mark="ok"), zone=Zone.SHELL, config=library)
        in_core = source.format(mark="E: DI002, DI003")
        self.assert_typed_marks(in_core, zone=Zone.CORE, config=library)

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


class Di004Test(RuleTestCase):
    rules = di.RULES

    SOURCE: Final = """
        import logging
        from pathlib import Path

        logger = logging.getLogger(__name__)

        class Handler:
            def log(self, event: str) -> None:
                print(event)

            def handle(self, event: str) -> int:
                self.log(event)
                return len(event)

        class AuditHandler(Handler):  # E: DI004
            def log(self, event: str) -> None:
                Path("audit.log").write_text(event)

        class LoggedHandler(Handler):  # E: DI004
            def log(self, event: str) -> None:
                logger.info("%s", event)

        class AlsoLogged(Handler):
            def log(self, event: str) -> None:
                super().log(event)
                logger.info("%s", event)

        class Silent(Handler):
            def log(self, event: str) -> None:
                pass

        class Named(Handler):
            def log(self, event: str) -> None:
                print("named", event)

            def name(self) -> str:
                return "named"

        class Prefixed(Handler):
            prefix = "> "

            def log(self, event: str) -> None:
                print(self.prefix + event)

        class Hook:
            def log(self, event: str) -> None:
                raise NotImplementedError

        class Printed(Hook):
            def log(self, event: str) -> None:
                print(event)

        class Counter:
            def __init__(self) -> None:
                self.count = 0

            def step(self) -> None:
                self.count += 1

        class Double(Counter):
            def step(self) -> None:
                self.count += 2

        class Waiter:
            async def wait(self) -> int:
                return await self.ready()

            async def ready(self) -> int:
                return 0

        class Quick(Waiter):
            async def wait(self) -> int:
                return await self.ready() + 1
        """

    def test_subclass_that_only_swaps_an_effect_reported(self) -> None:
        self.assert_typed_marks(self.SOURCE, zone=Zone.SHELL)
        self.assert_typed_marks(self.SOURCE.replace("  # E: DI004", ""), is_test=True)
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        unmarked = self.SOURCE.replace("  # E: DI004", "")
        self.assert_typed_marks(unmarked, zone=Zone.SHELL, config=library)

    def test_message_names_the_bases_and_methods(self) -> None:
        source = (
            "class A:\n"
            "    def a(self) -> None:\n        print('a')\n"
            "    def b(self) -> None:\n        print('b')\n"
            "class B:\n"
            "    def c(self) -> None:\n        print('c')\n"
            "class C(A, B):\n"
            "    def a(self) -> None:\n        print('A')\n"
            "    def b(self) -> None:\n        print('B')\n"
            "    def c(self) -> None:\n        print('C')\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what, "`C` subclasses `A` and `B` only to change the effect of `a`, `b` and `c`"
        )


if __name__ == "__main__":
    unittest.main()
