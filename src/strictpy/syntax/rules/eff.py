"""EFF: effects. Core and kernel code is deterministic and does not leak mutable state. Core."""

import ast
from typing import Final

from strictpy.config.model import PURE_ZONES, Zone
from strictpy.model.diagnostics import Diagnostic
from strictpy.model.rules import Level, RuleMeta
from strictpy.semantic.purity import Impure
from strictpy.syntax.callgraph import call_site, local_names
from strictpy.syntax.context import FileContext
from strictpy.syntax.effects import EFFECTFUL_CALLS, caller_owned, parameter_mutation
from strictpy.syntax.engine import SyntaxRule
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


EFF004: Final = RuleMeta(
    id="EFF004",
    title="Do not mutate parameters",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="callers don't expect the data they pass in to change.",
    fix="build and return a new value instead (e.g. `sorted(xs)`, `dataclasses.replace`).",
)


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


EFF002: Final = RuleMeta(
    id="EFF002",
    title="Call only pure functions",
    zones=PURE_ZONES,
    level=Level.GRAPH,
    why="a function that calls an impure function is impure itself.",
    fix="move the effect to the shell and pass its result in; if the callee really is "
    "pure, add it to `pure_functions` in [tool.strictpy].",
)


def _check_impure_calls(node: ast.AST, ctx: FileContext) -> tuple[Diagnostic, ...]:
    view = ctx.semantic
    purity = None if view is None else view.purity
    if view is None or purity is None or not isinstance(node, ast.Call):
        return ()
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


def _outermost_function(
    func: ast.FunctionDef | ast.AsyncFunctionDef, ctx: FileContext
) -> ast.FunctionDef | ast.AsyncFunctionDef:
    outer = func
    for ancestor in ctx.ancestors(func):
        if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
            outer = ancestor
    return outer


_FUNCTIONS: Final = (ast.FunctionDef, ast.AsyncFunctionDef)

RULES: Final = (
    SyntaxRule(meta=EFF002, node_types=(ast.Call,), check=_check_impure_calls),
    SyntaxRule(meta=EFF001, node_types=(ast.Call,), check=_check_effectful_call),
    SyntaxRule(meta=EFF003, node_types=(ast.Global, ast.Nonlocal), check=_check_global),
    SyntaxRule(meta=EFF004, node_types=_FUNCTIONS, check=_check_parameter_mutation),
    SyntaxRule(meta=EFF005, node_types=(*_FUNCTIONS, ast.Lambda), check=_check_escape),
    SyntaxRule(meta=EFF006, node_types=_FUNCTIONS, check=_check_alias),
)
