"""Effect detection shared by rules and the call graph. Core."""

import ast
from typing import Final

from strictpy.semantic.view import SemanticView
from strictpy.syntax.context import FileContext
from strictpy.syntax.patterns import parameters, root_names

EFFECTFUL_CALLS: Final = frozenset(
    {
        "builtins.__import__",
        "builtins.breakpoint",
        "builtins.delattr",
        "builtins.eval",
        "builtins.exec",
        "builtins.exit",
        "builtins.globals",
        "builtins.input",
        "builtins.open",
        "builtins.print",
        "builtins.quit",
        "builtins.setattr",
        "datetime.date.today",
        "datetime.datetime.now",
        "datetime.datetime.today",
        "datetime.datetime.utcnow",
        "gc.collect",
        "importlib.import_module",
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
        "warnings.filterwarnings",
        "warnings.simplefilter",
        "warnings.warn",
    }
)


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


def caller_owned(func: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext) -> frozenset[str]:
    """Parameters that still refer to the caller's data: never rebound, not the receiver.

    `**kwargs` is a new dict on every call, so it is never the caller's.
    """
    fresh = None if func.args.kwarg is None else func.args.kwarg.arg
    names = [param.arg for param in parameters(func) if param.arg != fresh]
    if ctx.is_method(func) and names:
        names = names[1:]
    rebound = frozenset(
        node.id
        for node in ast.walk(func)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del)
    )
    return frozenset(names) - rebound


def parameter_mutation(
    node: ast.AST, owned: frozenset[str], ctx: FileContext, view: SemanticView
) -> str | None:
    match node:
        case ast.Assign(targets=targets) | ast.Delete(targets=targets):
            hits = tuple(t for t in targets if _root(t) & owned and not isinstance(t, ast.Name))
            return f"assigns to `{ast.unparse(hits[0])}`" if hits else None
        case ast.AugAssign(target=target) | ast.AnnAssign(target=target) if _root(
            target
        ) & owned and not isinstance(target, ast.Name):
            return f"assigns to `{ast.unparse(target)}`"
        case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if (
            method in MUTATING_METHODS and root_names(receiver) & owned
        ):
            receiver_type = view.type_of(receiver)
            if receiver_type is None or not view.judge.is_mutable_container(receiver_type):
                return None
            return f"calls `{ast.unparse(receiver)}.{method}()`"
        case _:
            return None


def _root(target: ast.expr) -> frozenset[str]:
    match target:
        case ast.Attribute(value=value) | ast.Subscript(value=value):
            return root_names(value)
        case _:
            return frozenset()
