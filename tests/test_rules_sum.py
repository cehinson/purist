import ast
import dataclasses
import unittest

from purist.config.model import ProjectKind, Zone
from purist.syntax.classes import class_entries
from purist.syntax.engine import run_syntax_rules
from purist.syntax.index import build_index
from purist.syntax.rules import sumtypes
from tests.support import DEFAULT_CONFIG, RuleTestCase, make_context, run


class Sum004Test(RuleTestCase):
    rules = sumtypes.RULES

    def test_abc_bases_by_what_they_hold(self) -> None:
        self.assert_marks(
            """
            from abc import ABC, abstractmethod
            from dataclasses import dataclass
            from typing import ClassVar, Final

            @dataclass(frozen=True)
            class Event(ABC):
                at: int

                @abstractmethod
                def label(self) -> str: ...

            @dataclass(frozen=True)
            class Opened(Event):
                def label(self) -> str:
                    return "opened"

            @dataclass
            class Draft(ABC):
                text: str

                @abstractmethod
                def render(self) -> str: ...

            @dataclass
            class Note(Draft):  # a record's fields are declared, not hidden state
                def render(self) -> str:
                    return self.text

            class Shape(ABC):
                kind: ClassVar[str]
                SIDES: Final = 0

                @abstractmethod
                def area(self) -> float: ...

                def double(self) -> float:
                    return 2 * self.area()

            class Square(Shape):
                kind = "square"

                def area(self) -> float:
                    return 1.0
            """,
        )

    def test_typed_dict_subclasses_only_add_keys(self) -> None:
        self.assert_marks(
            """
            from typing import TypedDict

            class Terms(TypedDict):
                price: int

            class Contract(Terms):
                title: str

            class Offer(Contract, total=False):
                note: str

            class Counter:
                def __init__(self) -> None:
                    self.count = 0

            class Fast(Counter):  # E: SUM004
                pass
            """,
        )

    def test_same_file_hierarchies(self) -> None:
        self.assert_marks(
            """
            from abc import ABC, abstractmethod
            from dataclasses import dataclass
            from enum import Enum
            from typing import Protocol

            class BaseHandler:
                def __init__(self): self.handled = 0
                def log(self): ...

            class OrderHandler(BaseHandler):  # E: SUM004
                pass

            class UrgentHandler(OrderHandler):  # E: SUM004
                pass

            class Helpers:
                def log(self): ...

            class Logged(Helpers):
                pass

            @dataclass(frozen=True)
            class Shape:
                name: str

            @dataclass(frozen=True)
            class Circle(Shape):
                radius: float

            class Handler(Protocol):
                def handle(self) -> None: ...

            class Real(Handler):
                def handle(self) -> None: ...

            class Repo(ABC):
                @abstractmethod
                def get(self): ...

            class SqlRepo(Repo):
                def get(self): ...

            class PartlyAbstract(ABC):
                @abstractmethod
                def a(self): ...
                def b(self): return self.a()

            class Concrete(PartlyAbstract):  # an ABC without state is an interface
                def a(self): ...

            class Stateful(ABC):
                def __init__(self): self.count = 0
                @abstractmethod
                def a(self): ...

            class Counted(Stateful):  # E: SUM004
                def a(self): ...

            class WithField(ABC):
                limit = 3
                @abstractmethod
                def a(self): ...
                def b(self): ...

            class Limited(WithField):  # E: SUM004
                def a(self): ...

            class AppError(Exception):
                pass

            class NotFound(AppError):
                pass

            class Imported(SomeLibraryBase):
                pass
            """,
            zone=Zone.SHELL,
        )

    def test_sum004_not_implemented_bases_are_interfaces(self) -> None:
        self.assert_marks(
            """
            class LyricsProvider:
                def __init__(self, name: str) -> None:
                    self.name = name

                def get_lyrics(self, song: str) -> str:
                    \"\"\"The lyrics of `song`.\"\"\"
                    raise NotImplementedError

                @property
                def site(self) -> str:
                    raise NotImplementedError("a provider names its site")

            class AzLyrics(LyricsProvider):
                def get_lyrics(self, song: str) -> str:
                    return song

            class HalfDone:
                def __init__(self) -> None:
                    self.name = "half"

                def get(self) -> str:
                    raise NotImplementedError

                def label(self) -> str:
                    return self.name

            class Done(HalfDone):  # E: SUM004
                pass

            class NoMethods:
                count = 0

            class Empty(NoMethods):  # E: SUM004
                pass

            class Other:
                def __init__(self) -> None:
                    self.seen = 0

                def get(self) -> str:
                    raise ValueError

            class Child(Other):  # E: SUM004
                pass
            """,
            zone=Zone.SHELL,
        )

    def test_sum004_library_users_extend_by_subclassing(self) -> None:
        source = """
            class Command:
                def __init__(self): self.params = []

            class Group(Command):  # {mark}
                pass
            """
        self.assert_marks(source.format(mark="E: SUM004"), zone=Zone.SHELL)
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_marks(source.format(mark="extension"), zone=Zone.SHELL, config=library)

    def test_message_names_where_the_state_comes_from(self) -> None:
        source = (
            "class A:\n    def __init__(self): self.n = 0\n"
            "class B(A):\n    pass\n"
            "class C(B):\n    pass\n"
        )
        found = run(source, self.rules, zone=Zone.SHELL)
        self.assertEqual(
            [d.what for d in found],
            [
                "`B` inherits mutable state from `A`",
                "`C` inherits mutable state from `A`, through `B`",
            ],
        )

    def test_bases_from_other_files_use_the_index(self) -> None:
        other = make_context("class Base:\n    count = 0\n", zone=Zone.SHELL, module="app.base")
        index = build_index(class_entries(other))
        ctx = make_context(
            "from app.base import Base\n\nclass Child(Base):\n    pass\n",
            zone=Zone.SHELL,
            module="app.child",
        )
        indexed = make_context(
            "from app.base import Base\n\nclass Child(Base):\n    pass\n",
            zone=Zone.SHELL,
            module="app.child",
            index=index,
        )
        self.assertEqual(run_syntax_rules(ctx, self.rules), ())
        found = run_syntax_rules(indexed, self.rules)
        self.assertEqual(tuple(d.rule_id for d in found), ("SUM004",))
        self.assertIsInstance(indexed.tree.body[1], ast.ClassDef)


if __name__ == "__main__":
    unittest.main()
