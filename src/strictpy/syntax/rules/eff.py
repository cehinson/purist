"""EFF: effects. Core and kernel code is deterministic and does not leak mutable state. Core."""

import ast
from typing import Final

from strictpy.config.model import PURE_ZONES, Zone
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.purity import Impure, PurityTable
from strictpy.semantic.view import SemanticView
from strictpy.syntax.callgraph import call_site, local_names
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import EFFECTFUL_CALLS, caller_owned, parameter_mutation
from strictpy.syntax.engine import Diagnostics, on, on_graph, on_typed
from strictpy.syntax.flow import Finding, State, Tracker, analyze
from strictpy.syntax.patterns import (
    direct_names,
    is_copy_of,
    is_fresh_mutable,
    parameters,
    root_names,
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


type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _check_effectful_call(node: ast.Call, ctx: FileContext) -> Diagnostics:
    name = ctx.qualified_name(node.func)
    if name not in EFFECTFUL_CALLS:
        return ()
    shown = name.removeprefix("builtins.")
    return (ctx.diagnostic(EFF001, node, f"{ctx.zone.value} code calls `{shown}()`"),)


def _check_global(node: ast.Global | ast.Nonlocal, ctx: FileContext) -> Diagnostics:
    keyword = "global" if isinstance(node, ast.Global) else "nonlocal"
    what = f"`{keyword} {', '.join(node.names)}` in {ctx.zone.value} code"
    return (ctx.diagnostic(EFF003, node, what),)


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


def _check_escape(node: Function, ctx: FileContext) -> Diagnostics:
    findings = analyze(node.body, frozenset(), _mutable_tracker(ctx))
    return tuple(
        ctx.diagnostic(EFF005, finding.node, _escape_message(finding)) for finding in findings
    )


def _check_lambda_escape(node: ast.Lambda, ctx: FileContext) -> Diagnostics:
    if not is_fresh_mutable(node.body, ctx):
        return ()
    return (ctx.diagnostic(EFF005, node, "lambda returns a new mutable value"),)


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


def _check_alias(node: Function, ctx: FileContext) -> Diagnostics:
    mutable_params = frozenset(
        param.arg for param in parameters(node) if _is_mutable_annotation(param.annotation, ctx)
    )
    if not mutable_params:
        return ()
    findings = analyze(node.body, mutable_params, _alias_tracker())
    return tuple(
        ctx.diagnostic(
            EFF006,
            finding.node,
            f"returns parameter `{sorted(root_names(finding.value) & finding.state)[0]}`"
            " or part of it",
        )
        for finding in findings
    )


EFF004: Final = RuleMeta(
    id="EFF004",
    title="Do not mutate parameters",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="callers don't expect the data they pass in to change.",
    fix="build and return a new value instead (e.g. `sorted(xs)`, `dataclasses.replace`).",
)


def _check_parameter_mutation(node: Function, ctx: FileContext, view: SemanticView) -> Diagnostics:
    owned = caller_owned(node, ctx)
    if not owned:
        return ()
    return tuple(
        ctx.diagnostic(EFF004, inner, f"{what}, mutating a parameter")
        for inner in ast.walk(node)
        if (what := parameter_mutation(inner, owned, ctx, view)) is not None
    )


EFF002: Final = RuleMeta(
    id="EFF002",
    title="Call only pure functions",
    zones=PURE_ZONES,
    level=Level.GRAPH,
    why="a function that calls an impure function is impure itself.",
    fix="move the effect to the shell and pass its result in; if the callee really is "
    "pure, add it to `pure_functions` in [tool.strictpy].",
)


def _check_impure_calls(
    node: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    if ctx.qualified_name(node.func) in EFFECTFUL_CALLS:
        return ()  # reported by EFF001
    function = ctx.enclosing_function(node)
    if function is None:
        return ()
    outermost = _outermost_function(function, ctx)
    site = call_site(node, local_names(outermost), ctx, view)
    if site is None or site.callee in purity.pure_zone_functions:
        return ()  # a core/kernel callee's own effects are reported inside it
    if not isinstance(purity.of_call(site), Impure):
        return ()
    what = f"`{site.shown}(...)` is impure: {purity.explain(site)}"
    return (ctx.diagnostic(EFF002, node, what),)


def _outermost_function(func: Function, ctx: FileContext) -> Function:
    outer = func
    for ancestor in ctx.ancestors(func):
        if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
            outer = ancestor
    return outer


RULES: Final = (
    on_graph(EFF002, ast.Call, _check_impure_calls),
    on(EFF001, ast.Call, _check_effectful_call),
    on(EFF003, ast.Global, _check_global),
    on(EFF003, ast.Nonlocal, _check_global),
    on_typed(EFF004, ast.FunctionDef, _check_parameter_mutation),
    on_typed(EFF004, ast.AsyncFunctionDef, _check_parameter_mutation),
    on(EFF005, ast.FunctionDef, _check_escape),
    on(EFF005, ast.AsyncFunctionDef, _check_escape),
    on(EFF005, ast.Lambda, _check_lambda_escape),
    on(EFF006, ast.FunctionDef, _check_alias),
    on(EFF006, ast.AsyncFunctionDef, _check_alias),
)
