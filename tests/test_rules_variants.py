"""SUM006 and SUM007: closed sets of cases written as strings or optional fields."""

import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Final

from strictpy.backends.mypy_backend import MypyBackend
from strictpy.check import Source, check_sources
from strictpy.config.model import Config, Zone
from strictpy.syntax.rules import variants
from tests.support import RuleTestCase, run_typed

SUM006_RULES: Final = tuple(rule for rule in variants.RULES if rule.meta.id == "SUM006")
SUM007_RULES: Final = tuple(rule for rule in variants.RULES if rule.meta.id == "SUM007")


class StringFieldsTest(RuleTestCase):
    rules = SUM006_RULES

    def test_sum006_str_fields_compared_with_several_literals_reported(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass
            from typing import ClassVar

            @dataclass(frozen=True)
            class Base:
                kind: str  # E: SUM006

            @dataclass(frozen=True)
            class Order(Base):
                status: str  # E: SUM006
                note: str
                code: str
                label: str | None
                tag: str
                flag: str
                other: str
                text: str
                DEFAULT: ClassVar[str] = "x"  # E: SUM006

            class Plain:
                def __init__(self) -> None:
                    self.mode = "a"

            def route(order: Order, plain: Plain) -> int:
                if order.status == "paid":
                    return 1
                elif order.status in ("open", "held"):
                    return 2
                if order.note != "x":
                    return 3
                elif "a" == order.note:
                    return 3
                if order.code in ("a", 1):
                    return 4
                elif order.code == "b":
                    return 4
                if order.label == "a":
                    return 5
                elif order.label == "b":
                    return 5
                if order.tag in {"a"}:
                    return 6
                elif order.tag == "c" < "d":
                    return 6
                if order.flag in ("a", "b"):
                    return 7
                if order.flag == "c":
                    return 7
                if order.other == "x":
                    return 8
                elif order.flag == "y":
                    return 8
                if plain.mode == "a":
                    return 9
                elif plain.mode == "b":
                    return 9
                if order.DEFAULT == "x":
                    return 10
                elif order.DEFAULT == "y":
                    return 10
                if Order.DEFAULT == "z":
                    return 10
                elif Order.DEFAULT == "w":
                    return 10
                match order.kind:
                    case "a":
                        return 11
                    case "b" | "c":
                        return 11
                    case str():
                        return 12
                match order.note:
                    case "a" | "b":
                        return 13
                    case _:
                        return 14
                if order.code == "x":
                    return 15
                elif order.code == "y":
                    return 15
                else:
                    return len(order.code)  # open: the fallback uses the value
                match order.tag:
                    case "x":
                        return 16
                    case "y":
                        return 16
                    case other:
                        return len(order.tag + other)
                if order.text == "(":
                    return 17
                elif order.text in (")", "]"):
                    return 17  # punctuation: open text, like a token's
            """,
            zone=Zone.SHELL,
        )

    def test_sum006_message_lists_the_literals_and_the_fix(self) -> None:
        cases = "".join(f'        case "s{n}":\n            return {n}\n' for n in range(8))
        source = (
            "from dataclasses import dataclass\n\n"
            "@dataclass(frozen=True)\nclass Item:\n    state: str\n\n"
            f"def rank(item: Item) -> int:\n    match item.state:\n{cases}"
            "        case _:\n            return -1\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        shown = '"s0", "s1", "s2", "s3", "s4", "s5", ...'
        self.assertEqual(found.what, f"`Item.state` is a `str` the code compares with {shown}")
        self.assertEqual(found.fix, f"type it as `Literal[{shown}]`, or an `Enum`.")

    def test_sum006_classes_inside_functions_and_library_classes_skipped(self) -> None:
        self.assert_typed_marks(
            """
            import argparse
            from dataclasses import dataclass

            def make() -> object:
                @dataclass(frozen=True)
                class Local:
                    state: str

                local = Local("a")
                if local.state == "a":
                    return 1
                elif local.state == "b":
                    return 2
                return 3

            def parse(ns: argparse.Namespace, e: SyntaxError) -> int:
                if e.msg == "a":
                    return 1
                elif e.msg == "b":
                    return 2
                return 3
            """,
            zone=Zone.SHELL,
        )

    def test_sum006_comparisons_in_tests_dont_count(self) -> None:
        domain = """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Rule:
                id: str

            def disabled(rule: Rule) -> bool:
                return rule.id == "A"
            """
        test = """
            from app.rules import Rule

            def test_ids() -> None:
                rule = Rule("B")
                if rule.id == "B":
                    pass
                elif rule.id == "C":
                    pass
            """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "app").mkdir()
            (root / "app" / "__init__.py").write_text("")
            (root / "app" / "rules.py").write_text(textwrap.dedent(domain))
            (root / "tests").mkdir()
            (root / "tests" / "test_rules.py").write_text(textwrap.dedent(test))
            files = (root / "app" / "rules.py", root / "tests" / "test_rules.py")
            facts = MypyBackend().analyze(files, root, search_paths=(root,), names=())
        sources = (
            Source("app/rules.py", "app.rules", False, False, textwrap.dedent(domain)),
            Source(
                "tests/test_rules.py", "tests.test_rules", False, False, textwrap.dedent(test), True
            ),
        )
        found = check_sources(sources, Config(), facts, SUM006_RULES)
        self.assertEqual(found, ())


class ExclusiveFieldsTest(RuleTestCase):
    rules = SUM007_RULES

    def test_sum007_validators_checking_which_optional_fields_are_set_reported(self) -> None:
        self.assert_marks(
            """
            from dataclasses import dataclass
            from typing import Optional, Union
            from pydantic import BaseModel, model_validator

            @dataclass(frozen=True)
            class Payment:
                card: str | None = None
                iban: Optional[str] = None
                cash: Union[int, None] = None
                note: None | str = None
                amount: int | str | None = None
                count: int = 0
                plain: Union[int, str] = 0
                text: "str | None" = None

                def __post_init__(self) -> None:
                    if (self.card is None) == (self.iban is None):  # E: SUM007
                        raise ValueError("exactly one of card, iban")
                    if self.cash is not None and self.note is not None:  # E: SUM007
                        raise ValueError("not both")
                    if not (self.card is None) ^ (self.amount is None):  # E: SUM007
                        raise ValueError
                    if self.card is not None and self.count > 0:
                        raise ValueError("a range check, not a case")
                    if self.card is None and self.iban is None:
                        print("no raise: not a check")
                    if self.card is None:
                        raise ValueError("one field only")
                    if self.card is None and other() is None:
                        raise ValueError

            class Model(BaseModel):
                a: int | None = None
                b: int | None = None

                @model_validator(mode="after")
                def one_of(self) -> "Model":
                    if self.a is None and self.b is None:  # E: SUM007
                        raise ValueError("need one")
                    return self

                def total(self) -> int:
                    if self.a is None and self.b is None:
                        raise ValueError("not a validator")
                    return 0

            @dataclass(frozen=True)
            class OneOptional:
                a: int | None = None
                b: int = 0

                def __post_init__(self) -> None:
                    if self.a is None and self.b is None:
                        raise ValueError
            """,
            zone=Zone.SHELL,
        )

    def test_sum007_message_names_the_fields(self) -> None:
        source = (
            "from dataclasses import dataclass\n\n"
            "@dataclass(frozen=True)\nclass Pay:\n    card: str | None\n    iban: str | None\n\n"
            "    def __post_init__(self) -> None:\n"
            "        if self.card is not None and self.iban is not None:\n"
            "            raise ValueError\n"
        )
        (found,) = run_typed(source, self.rules)
        self.assertEqual(
            found.what,
            "`Pay` checks which of `card`, `iban` are set: they are cases of a union, "
            "not optional fields",
        )


if __name__ == "__main__":
    unittest.main()
