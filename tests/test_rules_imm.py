import unittest

from purist.config.model import Zone
from purist.syntax.rules import imm
from tests.support import RuleTestCase, run


class Imm001Test(RuleTestCase):
    rules = imm.RULES

    def test_plain_classes_in_core(self) -> None:
        self.assert_marks(
            """
            from abc import ABC, abstractmethod
            from dataclasses import dataclass
            from enum import Enum
            from typing import NamedTuple, Protocol

            class Cart:  # E: IMM001
                pass

            class Base(ABC):  # E: IMM001
                pass

            class Store(ABC):
                @abstractmethod
                def get(self, key: str) -> str: ...

            class Repo(ABC):
                @abstractmethod
                def load(self, key: str) -> str: ...
                def load_or(self, key: str, default: str) -> str:
                    return self.load(key) or default

            class Counter(ABC):  # E: IMM001
                def __init__(self) -> None:
                    self.count = 0
                @abstractmethod
                def step(self) -> None: ...

            class Legacy:  # E: IMM001
                def __init__(self) -> None:
                    self.items = []
                def add(self) -> None:
                    raise NotImplementedError

            @dataclass(frozen=True)
            class Item:
                name: str

            class Color(Enum):
                RED = 1

            class Point(NamedTuple):
                x: int

            class HasPrice(Protocol):
                def price(self) -> int: ...

            class DomainError(Exception):
                pass

            class Insufficient(DomainError):
                pass

            class FromElsewhere(SomeImportedBase):
                pass
            """,
        )

    def test_typed_dict_message(self) -> None:
        found = run(
            "from typing import TypedDict\nclass Token(TypedDict):\n    level: int\n", self.rules
        )
        self.assertEqual(
            [d.what for d in found],
            ["core class `Token` is a `TypedDict`, a plain dict at runtime"],
        )

    def test_shell_may_have_plain_classes(self) -> None:
        self.assert_marks("class Service:\n    pass\n", zone=Zone.SHELL)


class Imm002Test(RuleTestCase):
    rules = imm.RULES

    def test_frozen_records(self) -> None:
        self.assert_marks(
            """
            import dataclasses
            import attrs
            from dataclasses import dataclass
            from pydantic import BaseModel, ConfigDict

            @dataclass  # E: IMM002
            class A:
                x: int

            @dataclasses.dataclass(frozen=False)  # E: IMM002
            class B:
                x: int

            @attrs.define  # E: IMM002
            class C:
                x: int

            class D(BaseModel):  # E: IMM002
                x: int

            @dataclass(frozen=True, slots=True)
            class E:
                x: int

            @attrs.frozen
            class F:
                x: int

            class G(BaseModel):
                model_config = ConfigDict(frozen=True)

            class H(BaseModel, frozen=True):
                x: int
            """,
            zone=Zone.SHELL,
        )


class Imm006Test(RuleTestCase):
    rules = imm.RULES

    def test_imm006_ctypes_layout_lists_not_reported(self) -> None:
        self.assert_marks(
            """
            import ctypes

            class Point(ctypes.Structure):
                _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int)]
                cache = []  # E: IMM006

            class Plain:
                _fields_ = []  # E: IMM006
            """,
            zone=Zone.SHELL,
        )

    def test_mutable_class_attributes(self) -> None:
        self.assert_marks(
            """
            from collections import defaultdict
            from dataclasses import dataclass, field

            class Registry:
                handlers = {}  # E: IMM006
                names: list[str] = []  # E: IMM006
                counts = defaultdict(int)  # E: IMM006
                __slots__ = ["a"]
                codes = frozenset({1, 2})

            @dataclass(frozen=True)
            class Order:
                items: tuple[int, ...] = field(default_factory=tuple)
            """,
            zone=Zone.SHELL,
        )


class Imm007Test(RuleTestCase):
    rules = imm.RULES

    def test_setattr_outside_construction(self) -> None:
        self.assert_marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Order:
                total: int

                def __post_init__(self):
                    object.__setattr__(self, "total", 1)

                def rename(self, name):
                    object.__setattr__(self, "name", name)  # E: IMM007
                    super().__setattr__("name", name)  # E: IMM007
                    object.__setattr__(other, "name", name)

            @dataclass(frozen=True)
            class Model:
                x: int = 0

                def __setattr__(self, name, value):
                    super().__setattr__(name, value)

                def __copy__(self):
                    new = Model()
                    object.__setattr__(new, "x", 1)
                    return new
            """,
        )


if __name__ == "__main__":
    unittest.main()
