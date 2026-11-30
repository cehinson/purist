import dataclasses
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Final, override

from strictpy.backends.mypy_backend import MypyBackend
from strictpy.check import Source, semantic_view, type_judge
from strictpy.config.model import Zone
from strictpy.semantic.purity import FunctionNode
from strictpy.syntax.callgraph import function_nodes
from tests.support import DEFAULT_CONFIG, make_context

SOURCE: Final = """
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

@dataclass(frozen=True)
class Order:
    total: int

class Ledger:
    def __init__(self) -> None:
        self.entries: list[int] = []

    def record(self, order: Order) -> None:
        self.entries.append(order.total)
        print(order)

def apply(fn: Callable[[int], int], orders: list[int]) -> int:
    def double(x: int) -> int:
        return x * 2
    total = sum(fn(o) for o in orders)
    orders.append(total)
    return double(len(orders))

def stamp() -> datetime:
    return datetime.now()

def build() -> Ledger:
    Order(total=1)
    return Ledger()

def logged(fn: Callable[[], int]) -> Callable[[], int]:
    def wrapper() -> int:
        print("calling")
        return fn()
    return wrapper

def runs_helper() -> int:
    def helper() -> int:
        print("now")
        return 1
    return helper()
"""


def nodes_for(source: str) -> dict[str, FunctionNode]:
    text = textwrap.dedent(source)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "app").mkdir()
        (root / "app" / "__init__.py").write_text("", encoding="utf-8")
        (root / "app" / "mod.py").write_text(text, encoding="utf-8")
        facts = MypyBackend().analyze((root / "app" / "mod.py",), root)
    ctx = make_context(text, zone=Zone.SHELL, module="app.mod")
    source_file = Source("test.py", "app.mod", is_package=False, is_core_test=False, text=text)
    judge = type_judge((source_file,), DEFAULT_CONFIG, facts)
    typed = dataclasses.replace(ctx, semantic=semantic_view("app.mod", facts, judge))
    return {node.fullname: node for node in function_nodes(typed)}


class FunctionNodesTest(unittest.TestCase):
    nodes: dict[str, FunctionNode]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.nodes = nodes_for(SOURCE)

    def test_function_nodes_methods_and_functions_named_fully(self) -> None:
        self.assertEqual(
            set(self.nodes),
            {
                "app.mod.Ledger.__init__",
                "app.mod.Ledger.record",
                "app.mod.apply",
                "app.mod.stamp",
                "app.mod.build",
                "app.mod.logged",
                "app.mod.logged.<wrapper>",
                "app.mod.runs_helper",
            },
        )

    def test_function_nodes_returned_closure_not_folded_into_factory(self) -> None:
        self.assertEqual(self.nodes["app.mod.logged"].effects, ())
        wrapper = self.nodes["app.mod.logged.<wrapper>"]
        self.assertEqual([e.what for e in wrapper.effects], ["calls `print()`"])
        self.assertEqual(wrapper.calls, ())  # `fn()` is the decorated function's own node
        self.assertEqual(
            [e.what for e in self.nodes["app.mod.runs_helper"].effects], ["calls `print()`"]
        )

    def test_function_nodes_direct_effects(self) -> None:
        self.assertEqual(
            [e.what for e in self.nodes["app.mod.stamp"].effects],
            ["calls `datetime.datetime.now()`"],
        )
        self.assertEqual(
            [e.what for e in self.nodes["app.mod.Ledger.record"].effects], ["calls `print()`"]
        )
        apply_effects = [e.what for e in self.nodes["app.mod.apply"].effects]
        self.assertEqual(apply_effects, ["calls `orders.append()`, mutating a parameter"])

    def test_function_nodes_call_edges(self) -> None:
        record_calls = [c.callee for c in self.nodes["app.mod.Ledger.record"].calls]
        self.assertIn("builtins.list.append", record_calls)
        apply_calls = [c.callee for c in self.nodes["app.mod.apply"].calls]
        self.assertIn("builtins.sum", apply_calls)
        self.assertIn("builtins.len", apply_calls)
        self.assertNotIn(None, apply_calls)  # fn(...) and double(...) are not edges
        build_calls = [c.callee for c in self.nodes["app.mod.build"].calls]
        self.assertEqual(build_calls, ["app.mod.Ledger.__init__"])  # Order(...) is a value

    def test_super_is_not_an_edge(self) -> None:
        nodes = nodes_for(
            """
            class Failed(Exception):
                def __init__(self, reason: str) -> None:
                    super().__init__(reason)
            """
        )
        calls = [c.callee for c in nodes["app.mod.Failed.__init__"].calls]
        self.assertEqual(calls, ["builtins.BaseException.__init__"])


if __name__ == "__main__":
    unittest.main()
