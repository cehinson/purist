import ast
import dataclasses
import unittest

from purist.config.model import ProjectKind, Zone
from purist.syntax.classes import class_entries
from purist.syntax.engine import run_syntax_rules
from purist.syntax.index import build_index
from purist.syntax.rules import sumtypes
from tests.support import DEFAULT_CONFIG, RuleTestCase, make_context


class Sum004Test(RuleTestCase):
    rules = sumtypes.RULES

    def test_same_file_hierarchies(self) -> None:
        self.assert_marks(
            """
            from abc import ABC, abstractmethod
            from dataclasses import dataclass
            from enum import Enum
            from typing import Protocol

            class BaseHandler:
                def log(self): ...

            class OrderHandler(BaseHandler):  # E: SUM004
                pass

            @dataclass(frozen=True)
            class Shape:
                name: str

            @dataclass(frozen=True)
            class Circle(Shape):  # E: SUM004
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
                def get(self) -> str:
                    raise NotImplementedError

                def name(self) -> str:
                    return "half"

            class Done(HalfDone):  # E: SUM004
                pass

            class NoMethods:
                pass

            class Empty(NoMethods):  # E: SUM004
                pass

            class Other:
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
                def invoke(self): ...

            class Group(Command):  # {mark}
                pass
            """
        self.assert_marks(source.format(mark="E: SUM004"), zone=Zone.SHELL)
        library = dataclasses.replace(DEFAULT_CONFIG, kind=ProjectKind.LIBRARY)
        self.assert_marks(source.format(mark="extension"), zone=Zone.SHELL, config=library)

    def test_bases_from_other_files_use_the_index(self) -> None:
        other = make_context("class Base:\n    pass\n", zone=Zone.SHELL, module="app.base")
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
