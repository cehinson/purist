"""EFF: effects. Core and kernel code is deterministic and does not leak mutable state. Core."""

import ast
from collections.abc import Callable, Sequence
from typing import Final, assert_never

from purist.config.model import ALL_ZONES, PURE_ZONES, Zone
from purist.model.diagnostics import Diagnostic
from purist.model.rules import Level, RuleMeta
from purist.semantic.facts import (
    AnyT,
    CallableT,
    LiteralT,
    NamedT,
    NoneT,
    TupleT,
    TypeObjT,
    TypeRef,
    TypeVarT,
    UnionT,
    UnknownT,
    as_named,
    is_callable,
)
from purist.semantic.ownership import Result
from purist.semantic.purity import (
    PurityTable,
    Receiver,
    changes_parameter,
    is_impure,
    is_pure,
    receiver_for,
    unwrap,
)
from purist.semantic.view import SemanticView
from purist.syntax.callgraph import call_site, decorator_site, function_fullname, receiver_of
from purist.syntax.context import FileContext
from purist.syntax.effects import CALL_EFFECTS, EFFECTFUL_CALLS, Effect, parameter_mutation
from purist.syntax.engine import Diagnostics, on, on_graph, on_typed
from purist.syntax.flow import Finding, State, Tracker, analyze
from purist.syntax.patterns import direct_names, is_copy_of, is_fresh_mutable
from purist.syntax.scopes import FunctionScope, parameters, root_names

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
    fix="pass the value in, or return what should happen; the shell performs the effect.",
)
EFF003: Final = RuleMeta(
    id="EFF003",
    title="No `global` or `nonlocal`",
    zones=PURE_ZONES,
    level=Level.SYNTAX,
    why="hidden shared state makes results depend on call order.",
    fix="pass the value in and return the new value.",
)
EFF005: Final = RuleMeta(
    id="EFF005",
    title="Local mutable values don't escape",
    zones=frozenset({Zone.CORE}),
    level=Level.SYNTAX,
    why="building a mutable value locally is fine; handing it out shares mutable state.",
    fix="hand out an immutable copy: `tuple(x)`, `frozenset(x)`, or `MappingProxyType(x)`.",
)
EFF006: Final = RuleMeta(
    id="EFF006",
    title="Kernel returns only new values",
    zones=frozenset({Zone.KERNEL}),
    level=Level.SYNTAX,
    why="returning a parameter, or part of one, aliases the caller's data.",
    fix="return a newly built object (e.g. `a.copy()`, or fill `np.empty_like(a)`).",
)


type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _check_effectful_call(node: ast.Call, ctx: FileContext) -> Diagnostics:
    name = ctx.qualified_name(node.func)
    effect = None if name is None else CALL_EFFECTS.get(name)
    if name is None or effect is None:
        return ()
    shown = name.removeprefix("builtins.")
    what = f"{ctx.zone.value} code calls `{shown}()`"
    return (ctx.diagnostic(EFF001, node, what, fix=effect_fix(effect)),)


def effect_fix(effect: Effect) -> str:
    """How to move an effect of this kind out of core."""
    match effect:
        case Effect.CLOCK:
            return "add a `now: datetime` parameter; the shell reads the clock."
        case Effect.RANDOM:
            return "take the value, or a `random.Random`, as a parameter; the shell makes it."
        case Effect.IO:
            return "do the I/O in the shell and pass the data in as a value."
        case Effect.OUTPUT:
            return "return what to report as a value; the shell prints, logs or warns."
        case Effect.PROCESS:
            return "return a value that says what should happen; the shell controls the process."
        case Effect.DYNAMIC:
            return "call functions and set attributes directly, by name."
        case Effect.DEBUG:
            return "remove the debugging call."
        case _:
            assert_never(effect)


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
    title="Do not change parameters",
    zones=PURE_ZONES,
    level=Level.TYPED,
    why="callers don't expect the data they pass in to change.",
    fix="build and return a new value instead (e.g. `sorted(xs)`, `dataclasses.replace`).",
)


def _check_parameter_mutation(node: Function, ctx: FileContext, view: SemanticView) -> Diagnostics:
    ownership = ctx.scope(node).ownership

    def changes(expr: ast.expr) -> bool:
        return changes_parameter(ownership.of(expr))

    return _parameter_mutations(node, changes, ctx, view)


def _check_result_mutation(
    node: Function, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    """EFF004 for changes to what a project function returned (`store.find(k).name = x`),
    once the call graph tells what it returns."""
    ownership = ctx.scope(node).ownership

    def changes(expr: ast.expr) -> bool:
        owner = ownership.of(expr)
        return isinstance(owner.base, Result) and changes_parameter(purity.resolve(owner))

    return _parameter_mutations(node, changes, ctx, view)


def _parameter_mutations(
    node: Function, changes: Callable[[ast.expr], bool], ctx: FileContext, view: SemanticView
) -> Diagnostics:
    return tuple(
        ctx.diagnostic(EFF004, inner, f"{what}, mutating a parameter")
        for inner in ast.walk(node)
        if (what := parameter_mutation(inner, changes, view)) is not None
    )


EFF002: Final = RuleMeta(
    id="EFF002",
    title="Call only pure functions",
    zones=PURE_ZONES,
    level=Level.GRAPH,
    why="a function that calls an impure function is impure itself.",
    fix="move the effect to the shell and pass its result in; if the callee really is "
    "pure, add it to `pure_functions` in [tool.purist].",
)


def _check_impure_calls(
    node: ast.Call, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    if ctx.qualified_name(node.func) in EFFECTFUL_CALLS or _on_effectful_result(node, ctx):
        return ()  # reported by EFF001
    function = ctx.enclosing_function(node)
    if function is None or node in function.decorator_list:
        return ()  # a decorator: `_check_impure_decorators`
    outermost = _outermost_function(function, ctx)
    scope = ctx.scope(outermost)
    site = call_site(node, scope.local, ctx, view)
    if site is None:
        return ()
    owner = receiver_of(node, outermost, ctx, view)
    receiver = None if owner is None else receiver_for(purity.resolve(owner))
    if site.callee in purity.changing and receiver in {Receiver.PARAMETER, Receiver.SHARED}:
        # Changing `self` is no effect inside the method, so the call is where it shows.
        whose = "an object it was given" if receiver is Receiver.PARAMETER else "shared state"
        what = f"`{site.shown}(...)` changes {whose}: `{_short(site.callee)}` changes its object"
        return _once_per_function(node, scope, what, ctx)
    if site.callee in purity.pure_zone_functions:
        return ()  # a core/kernel callee's own effects are reported inside it
    if not is_impure(purity.of_call(site)):
        return ()
    what = f"`{site.shown}(...)` is impure: {purity.explain(site)}"
    return _once_per_function(node, scope, what, ctx)


def _on_effectful_result(node: ast.Call, ctx: FileContext) -> bool:
    """A method called on what an effectful call returned: `open(path).read()`. EFF001
    reports `open()`, and moving it to the shell takes `.read()` with it."""
    receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
    while receiver is not None:
        match receiver:
            case ast.Call(func=func) if ctx.qualified_name(func) in EFFECTFUL_CALLS:
                return True
            case ast.Call(func=ast.Attribute(value=inner)) | ast.Attribute(value=inner):
                receiver = inner
            case ast.Subscript(value=inner):
                receiver = inner
            case _:
                receiver = None
    return False


def _check_impure_decorators(
    node: Function, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    """A decorator whose wrapper is impure makes every call of the function impure."""
    found: list[Diagnostic] = []
    for decorator in node.decorator_list:
        site = decorator_site(decorator, ctx, view)
        if site is None or not is_impure(purity.of_call(site)):
            continue
        callee = None if site.callee is None else unwrap(site.callee, purity.verdicts)
        if callee in purity.pure_zone_functions:
            continue  # a core/kernel wrapper's own effects are reported inside it
        what = f"`{site.shown}` is impure: {purity.explain(site)}"
        found.append(ctx.diagnostic(EFF002, decorator, what))
    return tuple(found)


SHOWN_LINES: Final = 5


def _once_per_function(
    node: ast.Call, scope: FunctionScope, what: str, ctx: FileContext
) -> Diagnostics:
    """One report for a function's calls to the same callee: at the first, listing the
    lines of the others. Twenty `tokens.read()` calls are one problem with one fix."""
    same = scope.same_calls(node)
    if same[0] is not node:
        return ()
    lines = sorted({call.lineno for call in same[1:]} - {node.lineno})
    if not lines:
        return (ctx.diagnostic(EFF002, node, what),)
    shown = ", ".join(str(line) for line in lines[:SHOWN_LINES])
    more = f" and {len(lines) - SHOWN_LINES} more" if len(lines) > SHOWN_LINES else ""
    word = "line" if len(lines) == 1 else "lines"
    return (ctx.diagnostic(EFF002, node, f"{what} (also on {word} {shown}{more})"),)


def _short(fullname: str) -> str:
    """`Tree.relabel` for `app.domain.tree.Tree.relabel`."""
    return ".".join(fullname.split(".")[-2:])


def _outermost_function(func: Function, ctx: FileContext) -> Function:
    outer = func
    for ancestor in ctx.ancestors(func):
        if isinstance(ancestor, ast.FunctionDef | ast.AsyncFunctionDef):
            outer = ancestor
    return outer


CACHES: Final = frozenset({"functools.cache", "functools.lru_cache"})

EFF007: Final = RuleMeta(
    id="EFF007",
    title="Cached functions don't do I/O",
    in_tests=False,
    opt_in=True,
    zones=ALL_ZONES,
    level=Level.GRAPH,
    why="a cache keyed by the arguments keeps the first answer forever: a cached database "
    "read or clock read serves stale data, and the I/O silently stops happening.",
    fix="cache only pure functions; for I/O, read once in the composition root and pass the "
    "value in, or use a cache with expiry in the shell.",
)
EFF008: Final = RuleMeta(
    id="EFF008",
    title="Core functions return a value",
    in_tests=False,
    zones=frozenset({Zone.CORE}),
    level=Level.GRAPH,
    why="a pure function's result is all it does, so one that returns None does nothing: "
    "it is dead code, or it has an effect purist didn't catch.",
    fix="return the result, or move the function to the shell if it exists for an effect. "
    "A check that only raises (a validator) is fine.",
)


def _cache_decorator(func: Function, ctx: FileContext) -> str | None:
    for decorator in func.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = ctx.qualified_name(target)
        if name in CACHES:
            return name.rsplit(".", 1)[-1]
    return None


def _check_cached_io(
    node: Function, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    cache = _cache_decorator(node, ctx)
    fullname = function_fullname(node, ctx)
    path = None if fullname is None else purity.io.get(fullname)
    arguments = parameters(node)[1:] if ctx.is_method(node) else parameters(node)
    # Without arguments, a cached function is a lazily built singleton: other rules cover it.
    if cache is None or path is None or not arguments:
        return ()
    return (
        ctx.diagnostic(
            EFF007, node, f"`@{cache}` on `{node.name}`, which does I/O: {path.shown()}"
        ),
    )


def _check_returns_none(
    node: ast.FunctionDef, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    returns = node.returns
    if not (isinstance(returns, ast.Constant) and returns.value is None):
        return ()
    if node.name.startswith("__"):
        return ()  # a hook Python calls: `__init__`, `__post_init__`, `__exit__`, ...
    decorators = (ctx.qualified_name(d) for d in node.decorator_list)
    if any(d not in {"builtins.staticmethod", "builtins.classmethod"} for d in decorators):
        return ()  # registered, abstract, overloaded, ...: called for what it is, not does
    if _is_stub(node.body) or _checks_or_changes_something(node):
        return ()
    if not _does_nothing(node, ctx, view, purity):
        return ()
    return (ctx.diagnostic(EFF008, node, f"`{node.name}` returns None in core code"),)


def _does_nothing(
    node: ast.FunctionDef, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> bool:
    """Pure, given only immutable values, and calling nothing that raises: then it can't
    change anything a caller sees. With a mutable argument (or `self`), a helper may change
    it in ways purity doesn't count; a call to a validator makes it one."""
    fullname = function_fullname(node, ctx)
    signature = view.signature(node)
    if fullname is None or signature is None:
        return False
    if not is_pure(purity.verdicts.get(fullname)):
        return False
    judge = view.judge
    if any(
        is_callable(p.type) or judge.mutable_reason(p.type) is not None for p in signature.params
    ):
        return False
    return not any(
        isinstance(call, ast.Call) and view.definition_of(call.func) in purity.checking
        for call in ast.walk(node)
    )


def _is_stub(body: Sequence[ast.stmt]) -> bool:
    """Only a docstring, `pass` or `...`: an interface or a placeholder."""
    return all(
        isinstance(stmt, ast.Pass)
        or (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant))
        for stmt in body
    )


def _checks_or_changes_something(node: ast.FunctionDef) -> bool:
    """Raises, asserts or yields (a validator or generator), or visibly changes something:
    an attribute, an item, or a container (`self.n += 1`, `xs.append(1)`). Those effects
    are other rules' to report (EFF004, IMM001); this rule is for the ones nothing sees."""
    for inner in ast.walk(node):
        match inner:
            case ast.Raise() | ast.Assert() | ast.Yield() | ast.YieldFrom():
                return True
            case ast.Return(value=value) if value is not None and not (
                isinstance(value, ast.Constant) and value.value is None
            ):
                return True  # `-> None` on a function that returns a value: an accessor
            case ast.Global() | ast.Nonlocal():
                return True
            case (
                ast.Attribute(ctx=ast.Store() | ast.Del())
                | ast.Subscript(ctx=ast.Store() | ast.Del())
            ):
                return True
            case _:
                pass
    return False


EFF009: Final = RuleMeta(
    id="EFF009",
    title="Core output doesn't depend on set order",
    in_tests=False,
    opt_in=True,
    zones=frozenset({Zone.CORE}),
    level=Level.TYPED,
    why="a set of strings (or of objects) iterates in a different order in each process, "
    "because their hashes are randomized: a tuple or text built from it changes from run to "
    "run, which shows up as flaky tests and unstable output.",
    fix="sort it first (`tuple(sorted(names))`), or keep the items in a tuple or a dict.",
)
SETS: Final = frozenset(
    {
        "builtins.frozenset",
        "builtins.set",
        "collections.abc.Set",
        "collections.abc.MutableSet",
        "typing.AbstractSet",
        "typing.MutableSet",
    }
)
STABLE_HASHES: Final = frozenset({"builtins.bool", "builtins.float", "builtins.int"})
"""Element types whose hash, and so set order, is the same in every process."""
ORDERED_RESULTS: Final = frozenset({"builtins.list", "builtins.tuple", "builtins.enumerate"})


def _unstable_set(expr: ast.expr, view: SemanticView) -> str | None:
    """`expr` if it is a set whose iteration order changes between processes."""
    match as_named(view.type_of(expr)):
        case NamedT(fullname=name, args=(item, *_)) if name in SETS:
            return None if _hashes_the_same(item) else ast.unparse(expr)
        case NamedT() | None:
            return None


def _hashes_the_same(t: TypeRef) -> bool:
    """Whether values of type `t` hash the same in every process, so a set of them
    iterates in the same order. `Any` is given the benefit of the doubt."""
    match t:
        case NamedT(fullname=name):
            return name in STABLE_HASHES
        case AnyT():
            return True
        case (
            TupleT()
            | UnionT()
            | LiteralT()
            | CallableT()
            | TypeObjT()
            | NoneT()
            | TypeVarT()
            | UnknownT()
        ):
            return False


def _set_order_source(node: ast.expr, ctx: FileContext, view: SemanticView) -> str | None:
    """The set whose order this expression turns into an ordered result."""
    match node:
        case ast.ListComp(generators=[first, *_]):
            return _unstable_set(first.iter, view)
        case ast.Call(func=func, args=[argument]) if ctx.qualified_name(
            func
        ) in ORDERED_RESULTS or (isinstance(func, ast.Attribute) and func.attr == "join"):
            if isinstance(argument, ast.GeneratorExp | ast.ListComp):
                return _unstable_set(argument.generators[0].iter, view)
            return _unstable_set(argument, view)
        case _:
            return None


def _check_set_order(
    node: ast.ListComp | ast.Call, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    if isinstance(node, ast.ListComp) and isinstance(ctx.parent(node), ast.Call):
        return ()  # the call it is passed to decides: `sorted([...])` is fine
    source = _set_order_source(node, ctx, view)
    if source is None:
        return ()
    what = f"ordered result built from set `{source}`, whose order varies between runs"
    return (ctx.diagnostic(EFF009, node, what),)


EFF010: Final = RuleMeta(
    id="EFF010",
    title="Properties and dunder methods don't wait on I/O",
    in_tests=False,
    zones=ALL_ZONES,
    level=Level.GRAPH,
    why="reading an attribute, printing an object or comparing two looks free, so it ends "
    "up in loops, logs and `if` tests: a file read, query or subprocess hidden there runs "
    "once per item (N+1 queries).",
    fix="make it a method named for what it does (`load_owner()`), or load the value up "
    "front and pass it in.",
)
IMPLICIT_DUNDERS: Final = frozenset(
    {
        "__bool__",
        "__contains__",
        "__eq__",
        "__format__",
        "__ge__",
        "__gt__",
        "__hash__",
        "__le__",
        "__len__",
        "__lt__",
        "__ne__",
        "__repr__",
        "__str__",
    }
)
"""Methods Python calls for you: in `print`, `==`, `in`, `if obj:`, `len()`, dict keys."""


def _check_hidden_io(
    node: Function, ctx: FileContext, view: SemanticView, purity: PurityTable
) -> Diagnostics:
    is_property = _is_property(node, ctx)
    if not ctx.is_method(node) or not (is_property or node.name in IMPLICIT_DUNDERS):
        return ()
    fullname = function_fullname(node, ctx)
    path = None if fullname is None else purity.blocking.get(fullname)
    if path is None:
        return ()  # reading the clock or the environment is cheap: only waiting counts
    shown = f"property `{node.name}`" if is_property else f"`{node.name}`"
    return (ctx.diagnostic(EFF010, node, f"{shown} waits on I/O: {path.shown()}"),)


def _is_property(node: Function, ctx: FileContext) -> bool:
    """`@property`, or its `@name.setter` or `@name.deleter`."""
    return any(
        ctx.qualified_name(d) == "builtins.property"
        or (isinstance(d, ast.Attribute) and d.attr in {"setter", "deleter"})
        for d in node.decorator_list
    )


EFF011: Final = RuleMeta(
    id="EFF011",
    title="No resizing a collection while looping over it",
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="a list changed under its loop skips or repeats items without an error; a dict or "
    "set raises `RuntimeError` on the next step.",
    fix="loop over a copy (`for x in list(xs):`), or build the result "
    "(`xs = [x for x in xs if keep(x)]`).",
)
RESIZING_METHODS: Final = frozenset(
    {
        "add",
        "append",
        "appendleft",
        "clear",
        "difference_update",
        "discard",
        "extend",
        "extendleft",
        "insert",
        "intersection_update",
        "pop",
        "popitem",
        "popleft",
        "remove",
        "setdefault",
        "symmetric_difference_update",
        "update",
    }
)
VIEW_METHODS: Final = frozenset({"items", "keys", "values"})
LIST_APPENDS: Final = frozenset({"append", "extend"})


def _check_resized_while_looping(
    node: ast.For | ast.AsyncFor, ctx: FileContext, view: SemanticView
) -> Diagnostics:
    looped = _looped_collection(node.iter)
    t = None if looped is None else view.type_of(looped)
    if looped is None or t is None or not view.judge.is_mutable_container(t):
        return ()
    shown = ast.unparse(looped)
    # A list loop goes by index, so items appended at the end are reached in turn: a
    # worklist. Dicts, sets and deques raise on any change of size.
    appends = isinstance(t, NamedT) and t.fullname == "builtins.list"
    return tuple(
        ctx.diagnostic(EFF011, change, f"{what} while the loop goes over `{shown}`")
        for change, what in _resizes(node, shown, ctx)
        if not (appends and isinstance(change, ast.Call) and _appends(change))
    )


def _appends(call: ast.Call) -> bool:
    return isinstance(call.func, ast.Attribute) and call.func.attr in LIST_APPENDS


def _looped_collection(it: ast.expr) -> ast.expr | None:
    """`xs` in `for x in xs:` and `for k, v in d.items():`; None for anything else, such
    as a copy (`list(xs)`, `xs[:]`)."""
    match it:
        case ast.Name() | ast.Attribute():
            return it
        case ast.Call(func=ast.Attribute(value=value, attr=attr), args=[], keywords=[]) if (
            attr in VIEW_METHODS and isinstance(value, ast.Name | ast.Attribute)
        ):
            return value
        case _:
            return None


def _resizes(
    loop: ast.For | ast.AsyncFor, shown: str, ctx: FileContext
) -> tuple[tuple[ast.AST, str], ...]:
    """Changes to the size of `shown` in the loop's body that the loop keeps going after."""
    found: list[tuple[ast.AST, str]] = []
    for stmt in loop.body:
        for node in ast.walk(stmt):
            match node:
                case ast.Call(func=ast.Attribute(value=receiver, attr=method)) if (
                    method in RESIZING_METHODS and ast.unparse(receiver) == shown
                ):
                    what = f"`{shown}.{method}()` resizes `{shown}`"
                case ast.Delete(targets=targets) if any(
                    isinstance(t, ast.Subscript) and ast.unparse(t.value) == shown for t in targets
                ):
                    what = f"`del {shown}[...]` resizes `{shown}`"
                case _:
                    continue
            if not _stops_after(node, loop, ctx):
                found.append((node, what))
    return tuple(found)


def _stops_after(node: ast.AST, loop: ast.For | ast.AsyncFor, ctx: FileContext) -> bool:
    """The change is followed by `break`, `return` or `raise` in its block: the loop
    doesn't take another step (`xs.remove(x); break`)."""
    current: ast.AST = node
    ancestors = ctx.ancestors(node)
    for ancestor in ancestors[: ancestors.index(loop) + 1]:
        body = next(
            (
                block
                for field in ("body", "orelse", "finalbody")
                if isinstance(block := getattr(ancestor, field, None), list) and current in block
            ),
            None,
        )
        if body is not None and any(
            isinstance(stmt, ast.Break | ast.Return | ast.Raise)
            for stmt in body[body.index(current) :]
        ):
            return True
        current = ancestor
    return False


EFF012: Final = RuleMeta(
    id="EFF012",
    title="Methods don't hand out private mutable state",
    in_tests=False,
    opt_in=True,
    zones=ALL_ZONES,
    level=Level.TYPED,
    why="returning `self._items` lets every caller change the object's state behind its "
    "back, and the class can no longer keep its own rules.",
    fix="return a copy or a read-only view: `tuple(self._items)`, "
    "`MappingProxyType(self._items)`, `frozenset(self._ids)`.",
)


def _check_private_state(node: ast.Return, ctx: FileContext, view: SemanticView) -> Diagnostics:
    function = ctx.enclosing_function(node)
    if function is None or not ctx.on_instance(function) or function.name.startswith("_"):
        return ()
    positional = (*function.args.posonlyargs, *function.args.args)
    match node.value:
        case ast.Attribute(value=ast.Name(id=owner), attr=attr) if (
            positional
            and owner == positional[0].arg
            and attr.startswith("_")
            and not attr.startswith("__")
        ):
            pass
        case _:
            return ()
    t = view.type_of(node.value)
    if t is None or not view.judge.is_mutable_container(t):
        return ()
    what = f"`{function.name}` hands out `{ast.unparse(node.value)}`, which callers can change"
    return (ctx.diagnostic(EFF012, node, what),)


RULES: Final = (
    on_graph(EFF010, ast.FunctionDef, _check_hidden_io),
    on_graph(EFF010, ast.AsyncFunctionDef, _check_hidden_io),
    on_typed(EFF011, ast.For, _check_resized_while_looping),
    on_typed(EFF011, ast.AsyncFor, _check_resized_while_looping),
    on_typed(EFF012, ast.Return, _check_private_state),
    on_typed(EFF009, ast.ListComp, _check_set_order),
    on_typed(EFF009, ast.Call, _check_set_order),
    on_graph(EFF002, ast.Call, _check_impure_calls),
    on_graph(EFF002, ast.FunctionDef, _check_impure_decorators),
    on_graph(EFF002, ast.AsyncFunctionDef, _check_impure_decorators),
    on_graph(EFF007, ast.FunctionDef, _check_cached_io),
    on_graph(EFF007, ast.AsyncFunctionDef, _check_cached_io),
    on_graph(EFF008, ast.FunctionDef, _check_returns_none),
    on(EFF001, ast.Call, _check_effectful_call),
    on(EFF003, ast.Global, _check_global),
    on(EFF003, ast.Nonlocal, _check_global),
    on_typed(EFF004, ast.FunctionDef, _check_parameter_mutation),
    on_typed(EFF004, ast.AsyncFunctionDef, _check_parameter_mutation),
    on_graph(EFF004, ast.FunctionDef, _check_result_mutation),
    on_graph(EFF004, ast.AsyncFunctionDef, _check_result_mutation),
    on(EFF005, ast.FunctionDef, _check_escape),
    on(EFF005, ast.AsyncFunctionDef, _check_escape),
    on(EFF005, ast.Lambda, _check_lambda_escape),
    on(EFF006, ast.FunctionDef, _check_alias),
    on(EFF006, ast.AsyncFunctionDef, _check_alias),
)
