import dataclasses
import unittest
from typing import Final

from purist.config.model import ProjectKind, Zone
from purist.syntax.rules import inheritance
from purist.syntax.rules.inheritance import is_near_miss
from tests.support import DEFAULT_CONFIG, RuleTestCase, run, run_typed

ENABLED: Final = dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"INH004"}))
INCOMPLETE: Final = dataclasses.replace(DEFAULT_CONFIG, enable=frozenset({"INH006"}))
LIBRARY: Final = dataclasses.replace(INCOMPLETE, kind=ProjectKind.LIBRARY)


class Inh001Test(RuleTestCase):
    rules = inheritance.RULES

    def test_init_that_skips_the_base_init_reported(self) -> None:
        self.assert_marks(
            """
            from dataclasses import dataclass

            class Counter:
                def __init__(self) -> None:
                    self.count = 0

                def step(self) -> int:
                    self.count += 1
                    return self.count

            class Fast(Counter):
                def __init__(self) -> None:  # E: INH001
                    self.speed = 2

            class Faster(Fast):
                def __init__(self) -> None:  # E: INH001
                    self.speed = 3

            class Visitor:
                visit_tokens = True

                def __init__(self, visit_tokens: bool) -> None:
                    self.visit_tokens = visit_tokens

                def visit(self) -> bool:
                    return self.visit_tokens

            class Simple(Visitor):
                def __init__(self) -> None:
                    self.depth = 0

            class SetsItself(Counter):
                def __init__(self) -> None:
                    self.count = 10

            class Replaces(Counter):
                def __init__(self) -> None:
                    self.total = 0

                def step(self) -> int:
                    self.total += 1
                    return self.total

            class Calls(Counter):
                def __init__(self) -> None:
                    super().__init__()

            class Named(Counter):
                def __init__(self) -> None:
                    Counter.__init__(self)

            class NoInit(Counter):
                pass

            class Failure(Exception):
                def __init__(self) -> None:
                    self.code = 1

            @dataclass
            class Point:
                x: int

                def norm(self) -> int:
                    return abs(self.x)

            class Moved(Point):
                def __init__(self) -> None:  # E: INH001
                    self.y = 0
            """,
        )

    def test_attribute_the_subclass_defines_as_a_property_not_reported(self) -> None:
        self.assert_marks(
            """
            class Caller:
                def __init__(self, spec: str | None) -> None:
                    self.spec = spec

                def has_spec(self) -> bool:
                    return self.spec is not None

            class Subset(Caller):
                def __init__(self, orig: Caller) -> None:
                    self._orig = orig

                @property
                def spec(self) -> str | None:
                    return self._orig.spec
            """,
        )

    def test_reader_only_the_overridden_methods_call_not_reported(self) -> None:
        self.assert_marks(
            """
            class Worker:
                def __init__(self, treasury: str) -> None:
                    self._treasury = treasury

                def tick(self) -> str:
                    return self._run()

                def _run(self) -> str:
                    return self._jobs()

                def _jobs(self) -> str:
                    return self._treasury

            class FakeWorker(Worker):
                def __init__(self) -> None:
                    self.ticks = 0

                def tick(self) -> str:
                    return "fake"

            class PartlyFake(Worker):
                def __init__(self) -> None:  # E: INH001
                    self.ticks = 0

                def tick(self) -> str:
                    return self._run()

            class Unrelated:
                def __init__(self) -> None:
                    self.count = 0

            class StillFake(FakeWorker, Unrelated):
                def __init__(self) -> None:
                    self.speed = 1
            """,
        )

    def test_message_names_the_attribute_and_its_reader(self) -> None:
        source = (
            "class P:\n    def __init__(self) -> None:\n        self.x = 1\n"
            "    def show(self) -> int:\n        return self.x\n"
            "class Q(P):\n    def __init__(self) -> None:\n        pass\n"
        )
        (found,) = run(source, self.rules)
        self.assertEqual(
            found.what,
            "`Q.__init__` doesn't call `super().__init__()`, so `x` is never set, and "
            "`P.show` reads it",
        )


class Inh002Test(RuleTestCase):
    rules = inheritance.RULES

    def test_annotations_in_an_undecorated_dataclass_subclass_reported(self) -> None:
        self.assert_marks(
            """
            from dataclasses import dataclass
            from typing import ClassVar, Final

            import attrs

            @dataclass(frozen=True)
            class Event:
                at: int

            class Opened(Event):
                by: str = "x"  # E: INH002
                kind: ClassVar[str] = "opened"
                LIMIT: Final = 3
                count: int  # E: INH002

            class Closed(Opened):
                why: str  # E: INH002

            @dataclass(frozen=True)
            class Moved(Event):
                to: str

            @attrs.frozen
            class Shape:
                name: str

            class Square(Shape):
                side: float  # E: INH002

            class Unrelated:
                name: str
            """,
        )


class Inh003Test(RuleTestCase):
    rules = inheritance.RULES

    def test_typo_of_a_base_method_reported(self) -> None:
        self.assert_typed_marks(
            """
            import unittest

            class Formatter:
                def header(self) -> str:
                    return ""

                def get_name(self) -> str:
                    return ""

                def step(self) -> None: ...

                def render_page(self) -> str:
                    return ""

            class Html(Formatter):
                def heder(self) -> str:  # E: INH003
                    return "<h1>"

                def set_name(self) -> str:
                    return ""

                def steps(self) -> None: ...

                def rendr_pag(self) -> str:  # E: INH003
                    return ""

            class Header(Formatter):
                def header(self) -> str:
                    return "#"

                def headr(self) -> str:
                    return "close, but header is overridden"

            class Case(unittest.TestCase):
                def setup(self) -> None:  # E: INH003
                    pass

            class Routes(Formatter):
                @classmethod
                def headers(cls) -> None: ...

                def heade(self) -> str:
                    return "used by its own name below"

            Routes().heade()
            """,
            zone=Zone.SHELL,
        )

    def test_message_names_the_method_it_would_override(self) -> None:
        source = (
            "class A:\n    def header(self) -> str:\n        return ''\n"
            "class B(A):\n    def heder(self) -> str:\n        return ''\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            found.what, "`B.heder` overrides nothing; `A.header` is what it would override"
        )

    def test_near_miss(self) -> None:
        self.assertTrue(is_near_miss("setup", "setUp"))
        self.assertTrue(is_near_miss("heder", "header"))
        self.assertTrue(is_near_miss("hedaer", "header"))  # a swap is one edit
        self.assertTrue(is_near_miss("procss_itm", "process_item"))
        self.assertFalse(is_near_miss("header", "header"))
        self.assertFalse(is_near_miss("load", "lod"))  # too short to tell
        self.assertFalse(is_near_miss("get_name", "set_name"))
        self.assertFalse(is_near_miss("item", "items"))
        self.assertFalse(is_near_miss("step1", "step2"))
        self.assertFalse(is_near_miss("process_item", "procss_itm_x"))
        self.assertFalse(is_near_miss("create_from_ai", "create_from_zip"))
        self.assertTrue(is_near_miss("renderpage", "render_page"))


class Inh004Test(RuleTestCase):
    rules = inheritance.RULES

    def test_replacing_base_logic_reported_when_enabled(self) -> None:
        source = """
            from abc import ABC, abstractmethod
            from typing import final

            class Store(ABC):
                @abstractmethod
                def load(self, key: str) -> str | None: ...

                def get(self, key: str, default: str) -> str:
                    found = self.load(key)
                    return default if found is None else found

                def header(self) -> str:
                    return ""

                def close(self) -> None:
                    pass

                @final
                def name(self) -> str:
                    return "store"

                def __repr__(self) -> str:
                    return "Store()"

                @property
                def label(self) -> str:
                    return "store"

                @label.setter
                def label(self, value: str) -> None:
                    print(value)

            class Cached(Store):
                def load(self, key: str) -> str | None:
                    return None

                def get(self, key: str, default: str) -> str:  # E: INH004
                    return key

                def header(self) -> str:
                    return "cached"

                def close(self) -> None:
                    print("closed")

                def __repr__(self) -> str:
                    return "Cached()"

            class Labeled(Store):
                def load(self, key: str) -> str | None:
                    return None

                @property
                def label(self) -> str:  # E: INH004
                    return "labeled"

                @label.setter
                def label(self, value: str) -> None:
                    print(value)

            class Logged(Store):
                def load(self, key: str) -> str | None:
                    return None

                def get(self, key: str, default: str) -> str:
                    print(key)
                    return super().get(key, default)
            """
        self.assert_marks(source, config=ENABLED)
        self.assert_marks(source.replace("  # E: INH004", ""))
        self.assert_marks(source.replace("  # E: INH004", ""), config=ENABLED, is_test=True)


class Inh005Test(RuleTestCase):
    rules = inheritance.RULES

    def test_abstractmethod_outside_an_abc_reported(self) -> None:
        self.assert_marks(
            """
            import abc
            from abc import ABC, ABCMeta, abstractmethod
            from typing import Generic, Protocol, TypeVar

            T = TypeVar("T")

            class Plugin:  # E: INH005
                @abstractmethod
                def run(self) -> None: ...

            class Child(Plugin):  # E: INH005
                @abstractmethod
                def stop(self) -> None: ...

            class Typed(Generic[T]):  # E: INH005
                @abc.abstractmethod
                def get(self) -> T: ...

            class Real(ABC):
                @abstractmethod
                def run(self) -> None: ...

            class Narrower(Real):
                @abstractmethod
                def stop(self) -> None: ...

            class Meta(metaclass=ABCMeta):
                @abstractmethod
                def run(self) -> None: ...

            class Shape(Protocol):
                @abstractmethod
                def area(self) -> float: ...

            class Elsewhere(SomeLibraryBase):
                @abstractmethod
                def run(self) -> None: ...

            class FromElsewhere(Elsewhere):
                @abstractmethod
                def stop(self) -> None: ...
            """,
        )


class Inh006Test(RuleTestCase):
    rules = inheritance.RULES

    SOURCE: Final = """
        from abc import ABC, abstractmethod
        from typing import final

        class Shape(ABC):
            @abstractmethod
            def area(self) -> float: ...

            @abstractmethod
            def name(self) -> str: ...

        class Square(Shape):  # E: INH006
            def area(self) -> float:
                return 1.0

        class Partial(Shape):
            def area(self) -> float:
                return 2.0

        class Full(Partial):
            def name(self) -> str:
                return "full"

        class Declared(Shape, ABC):
            def area(self) -> float:
                return 3.0

        class Own(Shape):
            @abstractmethod
            def sides(self) -> int: ...

        @final
        class Done(Shape):
            def area(self) -> float:
                return 4.0

            def name(self) -> str:
                return "done"
        """

    def test_incomplete_class_nothing_subclasses_reported(self) -> None:
        self.assert_typed_marks(self.SOURCE, config=INCOMPLETE)
        self.assert_typed_marks(self.SOURCE.replace("  # E: INH006", ""))  # off by default
        (found,) = run_typed(self.SOURCE, self.rules, config=INCOMPLETE)
        self.assertEqual(found.what, "`Square` doesn't implement `name` and nothing subclasses it")

    def test_only_abstract_methods_python_enforces(self) -> None:
        self.assert_typed_marks(
            """
            from abc import abstractmethod
            from typing import TYPE_CHECKING, Protocol

            from not_installed import Base  # type: ignore[import-not-found]

            class Proxy(Protocol):
                def current(self) -> int: ...

            class Typed(Proxy):
                pass

            class Plain:  # E: INH005
                @abstractmethod
                def run(self) -> None: ...

            class Runner(Plain):
                pass

            class Unknown(Base):
                pass

            if TYPE_CHECKING:
                from abc import ABC

                class Shape(ABC):
                    @abstractmethod
                    def area(self) -> float: ...

                class Square(Shape): ...
            """,
            config=INCOMPLETE,
        )

    def test_library_classes_are_completed_by_users(self) -> None:
        self.assert_typed_marks(self.SOURCE.replace("  # E: INH006", ""), config=LIBRARY)

    def test_long_lists_are_cut(self) -> None:
        source = (
            "from abc import ABC, abstractmethod\nclass B(ABC):\n"
            + "".join(f"    @abstractmethod\n    def m{i}(self) -> None: ...\n" for i in range(5))
            + "class C(B):\n    pass\n"
        )
        (found,) = run_typed(source, self.rules, config=INCOMPLETE)
        self.assertEqual(
            found.what, "`C` doesn't implement `m0`, `m1`, `m2`, … and nothing subclasses it"
        )


if __name__ == "__main__":
    unittest.main()
