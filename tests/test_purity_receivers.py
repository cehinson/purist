"""Purity counts changes to shared state, and to objects a method is given."""

import unittest
from typing import Final

from strictpy.config.model import Zone
from strictpy.syntax.rules import eff, par
from tests.support import RuleTestCase, run_typed

EFF002_RULES: Final = tuple(rule for rule in eff.RULES if rule.meta.id == "EFF002")
PAR001_RULES: Final = tuple(rule for rule in par.RULES if rule.meta.id == "PAR001")

TREE: Final = """
class Tree:
    def __init__(self) -> None:
        self.name = ""
        self.parts: list[str] = []
        self.relabel()

    def relabel(self) -> None:
        self.name = "x"

    def grow(self) -> None:
        self.parts.append("p")

    def reset(self) -> None:
        self.relabel()

    def label(self) -> str:
        return self.name

    @classmethod
    def count(cls) -> int:
        cls.made = 1
        return cls.made

SHARED_TREE = Tree()
REGISTRY: dict[str, int] = {}
"""


class MethodsChangingObjectsTest(RuleTestCase):
    rules = EFF002_RULES

    def test_eff002_calls_that_change_a_given_or_shared_object_reported(self) -> None:
        self.assert_typed_marks(
            TREE
            + """
def rename(tree: Tree, **options: Tree) -> Tree:
    tree.relabel()  # E: EFF002
    tree.reset()  # E: EFF002
    tree.label()
    SHARED_TREE.grow()  # E: EFF002
    fresh = Tree()
    fresh.relabel()
    options["x"] = fresh
    return fresh
"""
        )

    def test_eff002_message_names_the_changing_method(self) -> None:
        source = (
            TREE
            + "\ndef f(tree: Tree) -> None:\n    tree.reset()\n"
            + "\ndef g(trees: tuple[Tree, ...]) -> None:\n"
            + "    def each(item: Tree) -> None:\n        item.grow()\n"
            + "    for one in trees:\n        each(one)\n"
        )
        found = run_typed(source, self.rules)
        self.assertEqual(
            [d.what for d in found],
            [
                "`tree.reset(...)` changes an object it was given: `Tree.reset` changes its object",
                "`item.grow(...)` changes an object it was given: `Tree.grow` changes its object",
            ],
        )


class SharedStateEffectsTest(RuleTestCase):
    rules = PAR001_RULES

    def test_par001_work_changing_shared_state_or_given_objects_is_impure(self) -> None:
        self.assert_typed_marks(
            TREE
            + """
from concurrent.futures import ThreadPoolExecutor

def tally(name: str) -> int:
    REGISTRY[name] = 1
    return len(REGISTRY)

def relabel_all(tree: Tree) -> str:
    tree.relabel()
    return tree.label()

def built(name: str) -> str:
    tree = Tree()
    tree.relabel()
    tree.parts.append(name)
    return tree.label()

def counted(name: str) -> int:
    return Tree.count()

from dataclasses import dataclass, replace

@dataclass(frozen=True)
class Settings:
    retries: int = 1

    def update(self, retries: int) -> "Settings":
        return replace(self, retries=retries)

SETTINGS = Settings()

def tuned(retries: int) -> int:
    return SETTINGS.update(retries).retries

class Labelled(Tree):
    def __init__(self) -> None:
        Tree.__init__(self)
        Tree.reset(self)

def caught(name: str) -> str:
    try:
        return name.upper()
    except ValueError as error:
        error.args = ()
        return ""

def matched(value: object) -> int:
    match value:
        case [*rest]:
            rest.append(1)
            return len(rest)
        case {"k": 1, **others}:
            others["k"] = 2
            return len(others)
        case Tree() as tree:
            tree.relabel()  # `tree` is `value`, the caller's object
            return 0
        case _:
            return 0

def nested(trees: tuple[Tree, ...]) -> int:
    def relabel(item: Tree) -> None:
        item.relabel()

    for each in trees:
        relabel(each)
    return len(trees)

def labelled(name: str) -> int:
    Labelled()
    return 0

def run(tree: Tree) -> None:
    with ThreadPoolExecutor() as pool:
        pool.submit(tally, "a")  # E: PAR001
        pool.submit(relabel_all, tree)  # E: PAR001
        pool.submit(built, "a")
        pool.submit(counted, "a")  # E: PAR001
        pool.submit(tuned, 3)
        pool.submit(caught, "a")
        pool.submit(matched, [1])  # E: PAR001
        pool.submit(nested, (tree,))  # E: PAR001
        pool.submit(labelled, "a")
""",
            zone=Zone.SHELL,
        )

    def test_par001_shared_change_is_explained(self) -> None:
        source = (
            TREE
            + "\nfrom concurrent.futures import ThreadPoolExecutor\n\n"
            + "def tally(name: str) -> int:\n    REGISTRY[name] = 1\n    return 1\n\n"
            + "def run() -> None:\n    with ThreadPoolExecutor() as pool:\n"
            + "        pool.submit(tally, 'a')\n"
        )
        (found,) = run_typed(source, self.rules, zone=Zone.SHELL)
        self.assertIn("changes `REGISTRY`, which outlives the call", found.what)


if __name__ == "__main__":
    unittest.main()
