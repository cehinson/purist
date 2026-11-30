"""EFF004 and EFF002 follow objects through aliases, loops, copies and containers."""

import unittest
from typing import Final

from strictpy.config.model import Zone
from strictpy.syntax.rules import eff
from tests.support import RuleTestCase

EFF004_RULES: Final = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF004")
EFF002_RULES: Final = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF002")

CLASSES: Final = """
import copy
from dataclasses import dataclass, field

@dataclass
class Line:
    name: str
    count: int = 0

@dataclass
class Order:
    paid: bool = False
    lines: list[Line] = field(default_factory=list)
    by_name: dict[str, Line] = field(default_factory=dict)
    first: Line | None = None
"""


class AliasesTest(RuleTestCase):
    rules = EFF004_RULES

    def test_eff004_changes_through_aliases_reported(self) -> None:
        self.assert_typed_marks(
            CLASSES
            + """
def pay(order: Order) -> None:
    same = order
    same.paid = True  # E: EFF004

def pay_all(orders: list[Order]) -> None:
    for o in orders:
        o.paid = True  # E: EFF004

def count_all(order: Order) -> None:
    for i, line in enumerate(order.lines):
        line.count = i  # E: EFF004
    for name, entry in order.by_name.items():
        entry.count = len(name)  # E: EFF004

def walk(order: Order) -> None:
    line = order.first
    while line is not None:
        line.count = 0  # E: EFF004
        line = None

def deep(order: Order) -> None:
    shallow = copy.copy(order)
    shallow.paid = True
    shallow.lines.append(Line("x"))  # E: EFF004

def copied_lines(order: Order) -> int:
    lines = order.lines.copy()
    lines.append(Line("x"))
    lines[0].count = 1  # E: EFF004
    return len(lines)

def nested(orders: list[Order]) -> None:
    grid = [[o] for o in orders]
    grid.append([])
    grid[0].append(Order())
    grid[0][0].paid = True  # E: EFF004
"""
        )

    def test_eff004_own_values_quiet(self) -> None:
        self.assert_typed_marks(
            CLASSES
            + """
def own_list(order: Order) -> int:
    lines = list(order.lines)
    lines.append(Line("x"))
    return len(lines)

def own_copy(order: Order) -> bool:
    fresh = copy.deepcopy(order)
    fresh.lines[0].count = 1
    fresh.paid = True
    return fresh.paid

def mixed(order: Order, flag: bool) -> int:
    line = order.first if flag else Line("y")
    if line is not None:
        line.count = 1
    return 0

def rebound(order: Order) -> bool:
    order = Order()
    order.paid = True
    return order.paid

def wrapped(order: Order) -> int:
    nodes = [order]
    nodes.append(Order())
    return len(nodes)

@dataclass
class Ticket:
    seat: str

    def copy(self) -> "Ticket":
        return Ticket(self.seat)

def reseat(ticket: Ticket) -> str:
    fresh = ticket.copy()
    fresh.seat = "B"
    return fresh.seat

def stripped(order: Order) -> int:
    for line in order.lines:
        name = line.name.strip()
        name += "!"
    return 0
"""
        )

    def test_eff004_on_non_ascii_line(self) -> None:
        self.assert_typed_marks(
            CLASSES + '\ndef pay(order: Order) -> None:\n    order.paid = "€" == ""  # E: EFF004\n'
        )


TREE: Final = """
class Tree:
    def __init__(self) -> None:
        self.name = ""
        self.children: list[Tree] = []

    def relabel(self) -> None:
        self.name = "x"

    def relabel_first(self) -> None:
        child = self.children[0]
        child.relabel()

    def first_named(self) -> None:
        for child in self.children:
            child.name = "y"
"""


class ChangingMethodsTest(RuleTestCase):
    rules = EFF002_RULES

    def test_eff002_changing_calls_through_aliases_reported(self) -> None:
        self.assert_typed_marks(
            TREE
            + """
def given(tree: Tree, trees: list[Tree]) -> None:
    same = tree
    same.relabel()  # E: EFF002
    for each in trees:
        each.relabel()  # E: EFF002
    tree.relabel_first()  # E: EFF002
    tree.first_named()  # E: EFF002
    built = Tree()
    built.relabel()
    built.relabel_first()
""",
            zone=Zone.CORE,
        )


STORE: Final = """
import copy
import heapq
from dataclasses import dataclass, field

@dataclass
class Item:
    name: str
    done: bool = False

    def __lt__(self, other: "Item") -> bool:
        return self.name < other.name

@dataclass
class Store:
    items: dict[str, Item] = field(default_factory=dict)
    heap: list[Item] = field(default_factory=list)

    def find(self, key: str) -> Item:
        return self.items[key]

    def find_via(self, key: str) -> Item:
        return self.find(key)

    def either(self, key: str) -> Item:
        return self.items[key] if key in self.items else Item("new")

    def mark_next(self) -> None:
        max(self.heap).done = True

    def rename_found(self, key: str) -> None:
        self.find(key).name = "x"

def first(items: list[Item]) -> Item:
    return items[0]

def loop(store: Store, key: str) -> Item:
    return loop(store, key)
"""


class CallResultsTest(RuleTestCase):
    rules = EFF004_RULES

    def test_eff004_changes_to_what_project_calls_return(self) -> None:
        self.assert_typed_marks(
            STORE
            + """
def rename(store: Store, key: str, items: list[Item]) -> None:
    item = store.find(key)
    item.name = "x"  # E: EFF004
    store.find_via(key).name = "y"  # E: EFF004
    first(items).done = True  # E: EFF004
    store.either(key).name = "z"
    loop(store, key).name = "w"
    first([Item("a")]).done = True
"""
        )

    def test_eff004_properties_are_calls(self) -> None:
        self.assert_typed_marks(
            """
            from dataclasses import dataclass, field

            @dataclass
            class Song:
                name: str
                tags: list[str] = field(default_factory=list)

                @property
                def json(self) -> dict[str, object]:
                    return {"name": self.name}

                @property
                def labels(self) -> list[str]:
                    return self.tags

            def tag(song: Song) -> None:
                data = song.json
                data["name"] = "x"
                song.labels.append("x")  # E: EFF004
            """
        )

    def test_eff004_changes_to_what_library_calls_return(self) -> None:
        self.assert_typed_marks(
            STORE
            + """
def library(table: dict[str, Item], heap: list[Item], items: list[Item]) -> None:
    heapq.heappop(heap).done = True  # E: EFF004
    items.pop().done = True  # E: EFF004
    next(iter(items)).done = True  # E: EFF004
    min(items).done = True  # E: EFF004
    max(items, key=lambda i: i.name).done = True  # E: EFF004
    copy.copy(table)["k"].done = True  # E: EFF004
    found = table.get("k")
    if found is not None:
        found.done = True  # E: EFF004
    copy.deepcopy(table)["k"].done = True
    table.get("k", Item("new")).done = True
    min(Item("a"), Item("b")).done = True
"""
        )


class CallResultReceiversTest(RuleTestCase):
    rules = EFF002_RULES

    def test_eff002_methods_that_change_what_they_return(self) -> None:
        self.assert_typed_marks(
            STORE
            + """
def bump(store: Store, key: str) -> None:
    store.mark_next()  # E: EFF002
    store.rename_found(key)  # E: EFF002
    Store().mark_next()
""",
            zone=Zone.CORE,
        )


if __name__ == "__main__":
    unittest.main()
