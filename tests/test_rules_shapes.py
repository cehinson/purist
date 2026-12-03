import dataclasses
import unittest
from typing import Final

from purist.config.model import Zone
from purist.syntax.rules import shapes
from tests.support import DEFAULT_CONFIG, RuleTestCase, run_typed

ENABLED: Final = dataclasses.replace(
    DEFAULT_CONFIG, enable=frozenset({"SUM008", "SUM009", "SUM011"})
)


class ShapesTest(RuleTestCase):
    rules = shapes.RULES

    def marks(self, source: str) -> None:
        self.assert_typed_marks(source, zone=Zone.SHELL, config=ENABLED)

    def test_sum008_isinstance_chain_over_own_subclasses_reported(self) -> None:
        self.marks(
            """
            class Event:
                pass

            class Placed(Event):
                pass

            class Cancelled(Event):
                pass

            class Refunded(Event):
                pass

            def handle(event: Event) -> str:
                if isinstance(event, Placed):  # E: SUM008
                    return "placed"
                elif isinstance(event, Cancelled):
                    return "cancelled"
                return "?"

            def one(event: Event) -> bool:
                if isinstance(event, Placed):
                    return True
                return False

            def mixed(event: Event) -> str:
                if isinstance(event, Placed):
                    return "placed"
                elif isinstance(event, str):
                    return "text"
                return "?"

            def builtin(value: object) -> str:
                if isinstance(value, int):
                    return "int"
                elif isinstance(value, str):
                    return "str"
                return "?"
            """
        )

    def test_sum008_special_cases_of_a_large_hierarchy_ignored(self) -> None:
        self.marks(
            """
            class Node:
                pass

            class Table(Node):
                pass

            class Row(Node):
                pass

            class Text(Node):
                pass

            class Link(Node):
                pass

            class Image(Node):
                pass

            def special(node: Node) -> str:
                if isinstance(node, Table):
                    return "table"
                elif isinstance(node, Row):
                    return "row"
                return "other"

            def strict(node: Node) -> str:
                if isinstance(node, Table):  # E: SUM008
                    return "table"
                elif isinstance(node, Row):
                    return "row"
                else:
                    raise ValueError(node)
            """
        )

    def test_sum008_override_and_covered_subclasses(self) -> None:
        self.marks(
            """
            class Node:
                def close(self, child: "Node") -> None: ...

            class Table(Node):
                def close(self, child: Node) -> None:
                    if isinstance(child, Head):
                        pass
                    elif isinstance(child, Body):
                        pass
                    else:
                        raise ValueError(child)

            class Head(Node):
                pass

            class Body(Node):
                pass

            class FancyHead(Head):
                pass

            def show(node: Node) -> str:
                if isinstance(node, Table):  # E: SUM008
                    return "t"
                elif isinstance(node, Head):
                    return "h"
                elif isinstance(node, Body):
                    return "b"
                return "?"
            """
        )

    def test_sum008_names_the_untested_subclasses(self) -> None:
        source = """
class Event:
    pass
class Placed(Event):
    pass
class Cancelled(Event):
    pass
class Refunded(Event):
    pass
def handle(event: Event) -> str:
    if isinstance(event, Placed):
        return "placed"
    elif isinstance(event, Cancelled):
        return "cancelled"
    return "?"
"""
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL, config=ENABLED)
        self.assertIn("not tested: `Refunded`", found.what)

    def test_sum009_flag_guarding_optional_field_reported(self) -> None:
        self.marks(
            """
            from dataclasses import dataclass

            @dataclass(frozen=True)
            class Result:
                ok: bool
                value: int | None
                error: str | None

            def show(result: Result) -> str:
                if result.ok:  # E: SUM009
                    return str(result.value)
                else:
                    return result.error or ""

            def early(result: Result) -> str:
                if not result.ok:  # E: SUM009
                    return result.error or ""
                return str(result.value)

            def truthy(result: Result) -> str:
                if result.value:
                    return str(result.value)
                return result.error or ""

            def no_exit(result: Result) -> str:
                if result.ok:
                    text = str(result.value)
                return result.error or ""

            def loose(text):
                return text

            def one_side(result: Result) -> str:
                if result.ok:
                    return str(result.value)
                return "failed"

            @dataclass(frozen=True)
            class Smtp:
                ssl: bool
                password: str | None

            def connect(smtp: Smtp) -> str:
                if smtp.ssl:
                    return f"ssl {smtp.password}"
                return f"plain {smtp.password}"

            def parse(text: str) -> tuple[bool, int | None]:  # E: SUM009
                return False, None

            def pair(text: str) -> tuple[bool, int]:
                return True, 1
            """
        )

    def test_sum011_tag_key_dispatch_reported(self) -> None:
        self.marks(
            """
            from typing import Any, Literal, TypedDict

            def handle(message: dict[str, Any]) -> str:
                if message["type"] == "order":  # E: SUM011
                    return message["sku"]
                elif message["type"] == "refund":
                    return message["reason"]
                return "?"

            def by_get(message: dict[str, str]) -> str:
                match message.get("kind"):  # E: SUM011
                    case "key":
                        return message["code"]
                    case "mouse":
                        return message.get("x", "")
                    case _:
                        return "?"
                return "?"

            def grouped(message: dict[str, Any]) -> str:
                if message["type"] in ("order", "preorder"):  # E: SUM011
                    return message["sku"]
                elif message["type"] in {"refund"}:
                    return message["reason"]
                elif message["type"] in ("x", 1):
                    return message["other"]
                return "?"

            def plain(kind: str) -> str:
                match kind:
                    case "a":
                        return "a"
                return "?"

            def route(scope: dict[str, Any]) -> str:
                if scope["type"] == "http":
                    return send(scope)
                elif scope["type"] == "websocket":
                    return send(scope)
                return "?"

            def send(scope: dict[str, Any]) -> str:
                return ""

            class Order(TypedDict):
                type: Literal["order", "refund"]
                sku: str
                reason: str

            def typed(message: Order) -> str:
                if message["type"] == "order":
                    return message["sku"]
                elif message["type"] == "refund":
                    return message["reason"]
                return "?"
            """
        )


if __name__ == "__main__":
    unittest.main()
