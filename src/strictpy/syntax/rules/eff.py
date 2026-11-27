"""EFF: effects. Core and kernel code is deterministic and does not leak mutable state. Core."""

import ast
from typing import Final

from strictpy.config.model import PURE_ZONES, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.syntax.context import FileContext
from strictpy.syntax.engine import SyntaxRule
from strictpy.syntax.flow import Finding, State, Tracker, analyze
from strictpy.syntax.patterns import (
    direct_names,
    is_copy_of,
    is_fresh_mutable,
    parameters,
    root_names,
)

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

MUTABLE_ANNOTATIONS: Final = frozenset(
    {
        "array.array",
        "builtins.bytearray",
        "builtins.dict",
        "builtins.list",
        "builtins.memoryview",
        "builtins.set",
        "collections.Counter",
        "collections.OrderedDict",
        "collections.defaultdict",
        "collections.deque",
        *(
            f"{module}.{name}"
            for module in ("typing", "collections.abc")
            for name in (
                "AbstractSet",
                "Collection",
                "Iterable",
                "Mapping",
                "MutableMapping",
                "MutableSequence",
                "MutableSet",
                "Sequence",
            )
        ),
        "numpy.ndarray",
        "numpy.typing.NDArray",
    }
)

EFF001: Final = RuleMeta(
    id="EFF001",
    title="No known effectful calls",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="time, randomness, and I/O make results unrepeatable and untestable.",
    fix="take the value as a parameter (e.g. `now: datetime`); the shell gets it from a service.",
)
EFF003: Final = RuleMeta(
    id="EFF003",
    title="No global or nonlocal",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="hidden shared state makes results depend on call order.",
    fix="pass the value in and return the new value.",
)
EFF005: Final = RuleMeta(
    id="EFF005",
    title="Local mutable values must not escape",
    zones=frozenset({Zone.CORE}),
    level=Level.SYNTAX,
    why="building a mutable value locally is fine; handing it out shares mutable state.",
    fix="hand out an immutable copy: `tuple(x)`, `frozenset(x)`, or `MappingProxyType(x)`.",
)
EFF006: Final = RuleMeta(
    id="EFF006",
    title="Kernel returns only fresh values",
    zones=frozenset({Zone.KERNEL}),
    level=Level.SYNTAX,
    why="returning a parameter, or part of one, aliases the caller's data.",
    fix="return a newly built object (e.g. `a.copy()`, or fill `np.empty_like(a)`).",
)


def _check_effectful_call(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.Call(func=func):
            name = ctx.qualified_name(func)
            if name in EFFECTFUL_CALLS:
                shown = name.removeprefix("builtins.")
                return (ctx.diagnostic(EFF001, node, f"{ctx.zone.value} code calls `{shown}()`"),)
            return ()
        case _:
            return ()


def _check_global(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.Global(names=names) | ast.Nonlocal(names=names):
            keyword = "global" if isinstance(node, ast.Global) else "nonlocal"
            what = f"`{keyword} {', '.join(names)}` in {ctx.zone.value} code"
            return (ctx.diagnostic(EFF003, node, what),)
        case _:
            return ()


def _mutable_tracker(ctx: FileContext) -> Tracker:
    def leaks(value: ast.expr, state: State) -> bool:
        return (
            is_fresh_mutable(value, ctx)
            or bool(direct_names(value) & state)
            or is_copy_of(value, state)
        )

    return Tracker(
        taints=leaks, iter_taints=lambda _value, _state: False, sink=leaks, store_sink=leaks
    )


def _escape_message(finding: Finding) -> str:
    names = sorted(direct_names(finding.value) & finding.state)
    match finding.node:
        case ast.Return():
            verb = "returned"
        case ast.Yield():
            verb = "yielded"
        case _:
            verb = f"stored in `{ast.unparse(finding.node)}`"
    if names:
        return f"local mutable `{names[0]}` is {verb}"
    return f"a new mutable value is {verb}"


def _check_escape(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.FunctionDef(body=body) | ast.AsyncFunctionDef(body=body):
            findings = analyze(body, frozenset(), _mutable_tracker(ctx))
            return tuple(
                ctx.diagnostic(EFF005, finding.node, _escape_message(finding))
                for finding in findings
            )
        case ast.Lambda(body=body) if is_fresh_mutable(body, ctx):
            return (ctx.diagnostic(EFF005, node, "lambda returns a new mutable value"),)
        case _:
            return ()


def _is_mutable_annotation(annotation: ast.expr | None, ctx: FileContext) -> bool:
    match annotation:
        case ast.Subscript(value=value):
            return ctx.qualified_name(value) in MUTABLE_ANNOTATIONS
        case ast.Name() | ast.Attribute():
            return ctx.qualified_name(annotation) in MUTABLE_ANNOTATIONS
        case _:
            return False


def _alias_tracker() -> Tracker:
    def aliases(value: ast.expr, state: State) -> bool:
        return bool(root_names(value) & state)

    return Tracker(taints=aliases, iter_taints=aliases, sink=aliases, store_sink=None)


def _check_alias(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    match node:
        case ast.FunctionDef(body=body) | ast.AsyncFunctionDef(body=body):
            mutable_params = frozenset(
                param.arg
                for param in parameters(node)
                if _is_mutable_annotation(param.annotation, ctx)
            )
            if not mutable_params:
                return ()
            findings = analyze(body, mutable_params, _alias_tracker())
            return tuple(
                ctx.diagnostic(
                    EFF006,
                    finding.node,
                    f"returns parameter `{sorted(root_names(finding.value) & finding.state)[0]}`"
                    " or part of it",
                )
                for finding in findings
            )
        case _:
            return ()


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

EFF004: Final = RuleMeta(
    id="EFF004",
    title="Do not mutate parameters",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="callers don't expect the data they pass in to change.",
    fix="build and return a new value instead (e.g. `sorted(xs)`, `dataclasses.replace`).",
)


def caller_owned(func: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext) -> frozenset[str]:
    """Parameters that still refer to the caller's data: never rebound, not the receiver."""
    names = [param.arg for param in parameters(func)]
    if ctx.is_method(func) and names:
        names = names[1:]
    rebound = frozenset(
        node.id
        for node in ast.walk(func)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store | ast.Del)
    )
    return frozenset(names) - rebound


def parameter_mutation(node: ast.AST, owned: frozenset[str], ctx: FileContext) -> str | None:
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
            receiver_type = None if ctx.semantic is None else ctx.semantic.type_of(receiver)
            judge = None if ctx.semantic is None else ctx.semantic.judge
            if receiver_type is None or judge is None:
                return None
            if not judge.is_mutable_container(receiver_type):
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


def _check_parameter_mutation(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    if ctx.semantic is None or not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return ()
    owned = caller_owned(node, ctx)
    if not owned:
        return ()
    return tuple(
        ctx.diagnostic(EFF004, inner, f"{what}, mutating a parameter")
        for inner in ast.walk(node)
        if (what := parameter_mutation(inner, owned, ctx)) is not None
    )


_FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef)

RULES: Final = (
    SyntaxRule(meta=EFF001, node_types=(ast.Call,), check=_check_effectful_call),
    SyntaxRule(meta=EFF003, node_types=(ast.Global, ast.Nonlocal), check=_check_global),
    SyntaxRule(meta=EFF004, node_types=_FUNCTIONS, check=_check_parameter_mutation),
    SyntaxRule(meta=EFF005, node_types=(*_FUNCTIONS, ast.Lambda), check=_check_escape),
    SyntaxRule(meta=EFF006, node_types=_FUNCTIONS, check=_check_alias),
)
