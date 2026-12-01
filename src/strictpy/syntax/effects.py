"""Effect detection shared by rules and the call graph. Core."""

import ast
from collections.abc import Callable
from enum import Enum
from types import MappingProxyType
from typing import Final

from strictpy.semantic.view import SemanticView


class Effect(Enum):
    """What an effectful call does, which decides how to move it out of core."""

    CLOCK = "clock"
    RANDOM = "random"
    IO = "io"
    OUTPUT = "output"
    PROCESS = "process"
    DYNAMIC = "dynamic"
    DEBUG = "debug"


CALL_EFFECTS: Final = MappingProxyType(
    {
        "builtins.__import__": Effect.DYNAMIC,
        "builtins.breakpoint": Effect.DEBUG,
        "builtins.delattr": Effect.DYNAMIC,
        "builtins.eval": Effect.DYNAMIC,
        "builtins.exec": Effect.DYNAMIC,
        "builtins.exit": Effect.PROCESS,
        "builtins.globals": Effect.DYNAMIC,
        "builtins.input": Effect.IO,
        "builtins.open": Effect.IO,
        "builtins.print": Effect.OUTPUT,
        "builtins.quit": Effect.PROCESS,
        "builtins.setattr": Effect.DYNAMIC,
        "datetime.date.today": Effect.CLOCK,
        "datetime.datetime.now": Effect.CLOCK,
        "datetime.datetime.today": Effect.CLOCK,
        "datetime.datetime.utcnow": Effect.CLOCK,
        "gc.collect": Effect.PROCESS,
        "importlib.import_module": Effect.DYNAMIC,
        "json.dump": Effect.IO,
        "json.load": Effect.IO,
        "marshal.dump": Effect.IO,
        "marshal.load": Effect.IO,
        "pathlib.Path.cwd": Effect.IO,
        "pathlib.Path.home": Effect.IO,
        "pickle.dump": Effect.IO,
        "pickle.load": Effect.IO,
        "tomllib.load": Effect.IO,
        "uuid.uuid1": Effect.RANDOM,
        "uuid.uuid4": Effect.RANDOM,
        "warnings.filterwarnings": Effect.OUTPUT,
        "warnings.simplefilter": Effect.OUTPUT,
        "warnings.warn": Effect.OUTPUT,
    }
)
EFFECTFUL_CALLS: Final = frozenset(CALL_EFFECTS)


IO_CALLS: Final = frozenset(
    {
        "builtins.exit",
        "builtins.input",
        "builtins.open",
        "builtins.quit",
        "datetime.date.today",
        "datetime.datetime.now",
        "datetime.datetime.today",
        "datetime.datetime.utcnow",
        "json.dump",
        "json.load",
        "marshal.dump",
        "marshal.load",
        "pathlib.Path.cwd",
        "pathlib.Path.home",
        "pickle.dump",
        "pickle.load",
        "tomllib.load",
        "uuid.uuid1",
        "uuid.uuid4",
    }
)
"""The `EFFECTFUL_CALLS` that reach outside the program: files, the console's input, the
clock, randomness, the process. A class that makes them is a service. `print()`,
`setattr()`, `warnings.warn()` and the like are effects, but debug output and dynamic
attributes don't make a tree or a record something to inject."""


BLOCKING_CALLS: Final = frozenset(
    {
        "builtins.input",
        "builtins.open",
        "json.dump",
        "json.load",
        "marshal.dump",
        "marshal.load",
        "pickle.dump",
        "pickle.load",
        "tomllib.load",
    }
)
"""The `EFFECTFUL_CALLS` that wait on files or the console. Reading the clock or making a
UUID is I/O, but returns at once."""


MUTATING_METHODS: Final = frozenset(
    {
        "add",
        "append",
        "appendleft",
        "clear",
        "difference_update",
        "discard",
        "extend",
        "extendleft",
        "fill",
        "insert",
        "intersection_update",
        "pop",
        "popitem",
        "popleft",
        "remove",
        "resize",
        "reverse",
        "rotate",
        "setdefault",
        "sort",
        "symmetric_difference_update",
        "update",
    }
)


def parameter_mutation(
    node: ast.AST, changes: Callable[[ast.expr], bool], view: SemanticView
) -> str | None:
    """How `node` changes an object its function's caller passed, if it does. `changes`
    says whether changing an object (`x` in `x.a = 1`) changes the caller's."""
    match node:
        case ast.Assign(targets=targets) | ast.Delete(targets=targets):
            hits = tuple(t for t in targets if _changes_object(t, changes))
            return f"assigns to `{ast.unparse(hits[0])}`" if hits else None
        case ast.AugAssign(target=target) | ast.AnnAssign(target=target) if _changes_object(
            target, changes
        ):
            return f"assigns to `{ast.unparse(target)}`"
        case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if (
            method in MUTATING_METHODS and changes(receiver)
        ):
            receiver_type = view.type_of(receiver)
            if receiver_type is None or not view.judge.is_mutable_container(receiver_type):
                return None
            return f"calls `{ast.unparse(receiver)}.{method}()`"
        case _:
            return None


def _changes_object(target: ast.expr, changes: Callable[[ast.expr], bool]) -> bool:
    match target:
        case ast.Attribute(value=value) | ast.Subscript(value=value):
            return changes(value)
        case _:
            return False
