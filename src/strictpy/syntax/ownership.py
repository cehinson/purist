"""Who owns the values a function works with (`semantic.ownership`), from its syntax. Core.

Each name gets one owner for the whole function, from all the places that bind it,
without regard to order: their common base with the freshest layers, or the function's
own when the bases differ. Bindings may refer to each other (`node = node.next`), so they
are worked out together until nothing changes.
"""

import ast
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final, final

from strictpy.semantic.facts import NamedT, TypeObjT
from strictpy.semantic.ownership import (
    IMMUTABLE,
    OWN,
    SHARED,
    Binds,
    Held,
    Operands,
    Owner,
    Parameter,
    Result,
    Returns,
    apply_any,
    join,
    returned,
)
from strictpy.semantic.view import SemanticView

type Function = ast.FunctionDef | ast.AsyncFunctionDef
type Shape = Owner | tuple[Owner, ...]
"""What a loop or an unpacking hands out: one value, or a tuple of values by position."""
type Qualified = Callable[[ast.expr], str | None]

SCOPES: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
ROUNDS: Final = 50

SHALLOW_COPIES: Final = frozenset(
    {
        "builtins.dict",
        "builtins.frozenset",
        "builtins.iter",
        "builtins.list",
        "builtins.reversed",
        "builtins.set",
        "builtins.sorted",
        "builtins.tuple",
        "collections.OrderedDict",
        "collections.deque",
        "copy.copy",
        "dataclasses.replace",
    }
)
"""Calls whose result is a new outer layer over their first argument's contents."""


@final
@dataclass(frozen=True, slots=True)
class Owners:
    """Owners of expressions, given the owners of names."""

    names: MappingProxyType[str, Owner]
    view: SemanticView | None = field(compare=False)
    qualified: Qualified = field(compare=False)
    """The file's name resolution (`FileContext.qualified_name`)."""

    def of(self, expr: ast.expr) -> Owner:  # noqa: PLR0912
        """Whose value `expr` is."""
        match expr:
            case ast.Name(id=name):
                return self.names.get(name, SHARED)  # not bound here: a global or builtin
            case ast.Attribute(value=value, attr=attr):
                getter = self._property(value, attr)
                if getter is not None:  # runs code, which may build a new value
                    return Owner(Result(getter, Operands(receiver=self.of(value))))
                return self.of(value).inside()
            case ast.Subscript(value=value, slice=ast.Slice()):
                return self.of(value).copied()
            case ast.Subscript(value=value):
                return self.of(value).inside()
            case ast.Starred(value=value) | ast.NamedExpr(value=value):
                return self.of(value)
            case ast.Constant() | ast.JoinedStr() | ast.Compare():
                return IMMUTABLE
            case ast.Tuple(elts=elements):
                return self._container(elements, new=False)
            case ast.List(elts=elements) | ast.Set(elts=elements):
                return self._container(elements, new=True)
            case ast.Dict(keys=keys, values=values):
                parts = (
                    self.of(v).inside() if k is None else self.of(v)
                    for k, v in zip(keys, values, strict=True)
                )
                return _new(join(parts).wrapped())
            case ast.ListComp(elt=element) | ast.SetComp(elt=element):
                return _new(self.of(element).wrapped())
            case ast.GeneratorExp(elt=element):
                return _new(self.of(element).wrapped())
            case ast.DictComp(value=value):
                return _new(self.of(value).wrapped())
            case ast.IfExp(body=body, orelse=orelse):
                return join((self.of(body), self.of(orelse)))
            case ast.BoolOp(values=values):
                return join(self.of(v) for v in values)
            case ast.Call():
                return self._call(expr)
            case _:
                return OWN

    def elements(self, iterable: ast.expr) -> Shape:
        """What a loop over `iterable` hands out."""
        match iterable:
            case ast.Call(func=func, args=[inner], keywords=[]) if (
                self.qualified(func) == "builtins.enumerate"
            ):
                return (IMMUTABLE, self.of(inner).inside())
            case ast.Call(func=func, args=args, keywords=[]) if self.qualified(
                func
            ) == "builtins.zip" and not any(isinstance(a, ast.Starred) for a in args):
                return tuple(self.of(a).inside() for a in args)
            case ast.Call(func=ast.Attribute(value=mapping, attr="items"), args=[], keywords=[]):
                inside = self.of(mapping).inside()
                return (inside, inside)
            case ast.Call(
                func=ast.Attribute(value=mapping, attr="keys" | "values"), args=[], keywords=[]
            ):
                return self.of(mapping).inside()
            case _:
                return self.of(iterable).inside()

    def augmented(self, target: ast.Name) -> Owner:
        """`x += ...`: a mutable container changes in place and keeps its owner; anything
        else is a new value."""
        view = self.view
        t = None if view is None else view.type_of(target)
        if view is not None and t is not None and view.judge.is_mutable_container(t):
            return IMMUTABLE  # no new value: joins to the name's other bindings
        return OWN

    def _property(self, value: ast.expr, attr: str) -> str | None:
        """`Class.attr` when `value.attr` is a property (or another method) of `value`'s
        class rather than a stored attribute. What it returns is that method's to say: for
        a project class, its code; otherwise it counts as new."""
        view = self.view
        t = None if view is None else view.type_of(value)
        if view is None or not isinstance(t, NamedT):
            return None
        facts = view.class_facts(t.fullname)
        return f"{t.fullname}.{attr}" if facts is not None and attr in facts.methods else None

    def _container(self, elements: Sequence[ast.expr], *, new: bool) -> Owner:
        parts = (
            self.of(e.value).inside() if isinstance(e, ast.Starred) else self.of(e)
            for e in elements
        )
        owner = join(parts).wrapped()
        return _new(owner) if new else owner

    def _call(self, call: ast.Call) -> Owner:
        name = self.qualified(call.func)
        args = call.args
        if name in SHALLOW_COPIES and args and not isinstance(args[0], ast.Starred):
            keywords = (self.of(k.value).wrapped() for k in call.keywords)
            return join((self.of(args[0]).copied(), *keywords))
        view = self.view
        if view is None:
            return OWN
        func = call.func
        if isinstance(func, ast.Attribute) and func.attr == "copy" and not args:
            t = view.type_of(func.value)
            if t is not None and view.judge.is_mutable_container(t):
                return self.of(func.value).copied()
        definition = view.definition_of(func)
        if definition is None or "__mypy-" in definition:
            return OWN
        operands = self._operands(call)
        library = view.library_returns.get(definition)
        if library is not None:
            return apply_any(library, operands)
        return Owner(Result(definition, operands))

    def _operands(self, call: ast.Call) -> Operands:
        func = call.func
        receiver = None
        through_class = False
        if isinstance(func, ast.Attribute):
            receiver = self.of(func.value)
            through_class = self.view is not None and isinstance(
                self.view.type_of(func.value), TypeObjT
            )
        starred = any(isinstance(arg, ast.Starred) for arg in call.args)
        return Operands(
            receiver=receiver,
            through_class=through_class,
            args=None if starred else tuple(self.of(arg) for arg in call.args),
            keywords=tuple((k.arg, self.of(k.value)) for k in call.keywords if k.arg is not None),
        )


@final
@dataclass(frozen=True, slots=True)
class Ownership:
    """The owner of each name in a function, and of what it returns."""

    owners: Owners
    returns: Returns | None

    def of(self, expr: ast.expr) -> Owner:
        """Whose value `expr` is."""
        return self.owners.of(expr)


type Thunk = Callable[[Owners], Shape]


@final
@dataclass(frozen=True, slots=True)
class Binding:
    """One place a name gets a value, as a function of the other names' owners."""

    name: str
    value: Thunk
    target: ast.Name | None = None
    """The name as written, for an assignment target."""


def ownership(  # noqa: PLR0913
    func: Function,
    nodes: Sequence[ast.AST],
    *,
    is_method: bool,
    on_instance: bool,
    view: SemanticView | None,
    qualified: Qualified,
) -> Ownership:
    """Work out who owns `func`'s names. `nodes` are all of its nodes (`ast.walk`)."""
    found = (
        *_parameters(func, is_method=is_method, on_instance=on_instance),
        *(binding for node in nodes for binding in _bindings(node, func)),
    )
    targets = frozenset(id(b.target) for b in found if b.target is not None)
    others = tuple(  # bound some way not followed here: the function's own
        _fixed(node.id, OWN)
        for node in nodes
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Store)
        and id(node) not in targets
    )
    shared = frozenset(
        name for node in nodes if isinstance(node, ast.Global) for name in node.names
    )
    names = _solve((*found, *others), shared, view, qualified)
    owners = Owners(names, view, qualified)
    binds = Binds.INSTANCE if on_instance else Binds.CLASS if is_method else Binds.FUNCTION
    results = _returned(func, nodes)
    returns = None if results is None else returned((owners.of(r) for r in results), binds)
    return Ownership(owners, returns)


def _fixed(name: str, owner: Owner) -> Binding:
    return Binding(name, lambda _owners: owner)


def _parameters(func: Function, *, is_method: bool, on_instance: bool) -> Iterator[Binding]:
    for position, arg in enumerate((*func.args.posonlyargs, *func.args.args)):
        if position == 0 and is_method:
            yield _fixed(
                arg.arg, Owner(Parameter(arg.arg, 0, is_self=True)) if on_instance else SHARED
            )
        else:
            yield _fixed(arg.arg, Owner(Parameter(arg.arg, position)))
    if func.args.vararg is not None:
        yield _fixed(func.args.vararg.arg, Owner(Parameter(func.args.vararg.arg, None)))
    for arg in func.args.kwonlyargs:
        yield _fixed(arg.arg, Owner(Parameter(arg.arg, None)))
    if func.args.kwarg is not None:
        yield _fixed(func.args.kwarg.arg, OWN)  # a new dict on every call


def _bindings(node: ast.AST, func: Function) -> Iterator[Binding]:  # noqa: PLR0912
    """The bindings `node` makes."""
    match node:
        case ast.Assign(targets=targets, value=value):
            for target in targets:
                yield from _bind(target, _unpacked(target, value))
        case ast.AnnAssign(target=target, value=ast.expr() as value):
            yield from _bind(target, _unpacked(target, value))
        case ast.NamedExpr(target=target, value=value):
            yield from _bind(target, lambda owners: owners.of(value))
        case ast.AugAssign(target=ast.Name() as augmented):
            yield from _bind(augmented, lambda owners: owners.augmented(augmented))
        case ast.For(target=target, iter=iterable) | ast.AsyncFor(target=target, iter=iterable):
            yield from _bind(target, lambda owners: owners.elements(iterable))
        case ast.comprehension(target=target, iter=iterable):
            yield from _bind(target, lambda owners: owners.elements(iterable))
        case ast.withitem(optional_vars=ast.expr() as target):
            yield from _bind(target, lambda _owners: OWN)
        case ast.ExceptHandler(name=str(name)) | ast.ClassDef(name=name):
            yield _fixed(name, OWN)
        case ast.Match(subject=subject, cases=cases):
            for case in cases:
                yield from _pattern(case.pattern, lambda owners: owners.of(subject))
        case ast.FunctionDef(name=name, args=args) | ast.AsyncFunctionDef(name=name, args=args) if (
            node is not func
        ):
            yield _fixed(name, OWN)
            yield from _nested_parameters(args)
        case ast.Lambda(args=args):
            yield from _nested_parameters(args)
        case ast.Import(names=aliases) | ast.ImportFrom(names=aliases):
            for alias in aliases:
                yield _fixed(alias.asname or alias.name.split(".")[0], SHARED)
        case _:
            pass


def _bind(target: ast.expr, value: Thunk) -> Iterator[Binding]:
    """`target = value`, for a name, a tuple of targets, or a starred target."""
    match target:
        case ast.Name(id=name):
            yield Binding(name, lambda owners: _one(value(owners)), target)
        case ast.Tuple(elts=elements) | ast.List(elts=elements):
            for i, element in enumerate(elements):
                yield from _bind(element, _part(value, i, len(elements)))
        case ast.Starred(value=inner):
            yield from _bind(inner, lambda owners: _one(value(owners)).copied())
        case _:
            pass  # `x.attr = ...`, `x[i] = ...`: changes an object, binds no name


def _part(value: Thunk, i: int, count: int) -> Thunk:
    """Element `i` of `count` when unpacking `value`: by position from a tuple display,
    else one layer into the value."""

    def part(owners: Owners) -> Shape:
        shape = value(owners)
        if isinstance(shape, tuple):
            return shape[i] if len(shape) == count else OWN
        return shape.inside()

    return part


def _one(shape: Shape) -> Owner:
    """A shape as one value: a tuple of values is a new tuple around them."""
    return join(shape).wrapped() if isinstance(shape, tuple) else shape


def _unpacked(target: ast.expr, value: ast.expr) -> Thunk:
    """What an assignment hands out: a tuple display unpacked into names by position,
    else one value."""
    match target, value:
        case (ast.Tuple() | ast.List(), ast.Tuple(elts=elements) | ast.List(elts=elements)) if (
            not any(isinstance(e, ast.Starred) for e in elements)
        ):
            return lambda owners: tuple(owners.of(e) for e in elements)
        case _:
            return lambda owners: owners.of(value)


def _nested_parameters(args: ast.arguments) -> Iterator[Binding]:
    """A nested function's or lambda's parameters: objects given to it, which the outer
    function's caller didn't pass."""
    for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
        yield _fixed(arg.arg, Owner(Parameter(arg.arg, None, outer=False)))
    for packed in (args.vararg, args.kwarg):
        if packed is not None:
            yield _fixed(packed.arg, OWN)


def _pattern(pattern: ast.pattern, value: Thunk) -> Iterator[Binding]:  # noqa: PLR0912
    """The names a `case` pattern binds, from the subject's owner."""

    def inside(owners: Owners) -> Shape:
        return _one(value(owners)).inside()

    def copied(owners: Owners) -> Shape:
        return _one(value(owners)).copied()

    match pattern:
        case ast.MatchAs(pattern=inner, name=name):
            if name is not None:
                yield Binding(name, lambda owners: _one(value(owners)))
            if inner is not None:
                yield from _pattern(inner, value)
        case ast.MatchOr(patterns=patterns):
            for inner in patterns:
                yield from _pattern(inner, value)
        case ast.MatchSequence(patterns=patterns):
            for inner in patterns:
                yield from _pattern(inner, inside)
        case ast.MatchStar(name=str(name)):
            yield Binding(name, copied)
        case ast.MatchMapping(patterns=patterns, rest=rest):
            for inner in patterns:
                yield from _pattern(inner, inside)
            if rest is not None:
                yield Binding(rest, copied)
        case ast.MatchClass(patterns=patterns, kwd_patterns=keywords):
            for inner in (*patterns, *keywords):
                yield from _pattern(inner, inside)
        case _:
            pass


def _solve(
    bindings: Iterable[Binding],
    shared: frozenset[str],
    view: SemanticView | None,
    qualified: Qualified,
) -> MappingProxyType[str, Owner]:
    """Each name's owner: the join of its bindings, repeated until nothing changes.
    Names start out immutable, which joins to anything, so a name bound only from itself
    (`x = x.next`, with no first value) stays immutable and is never said to be changed."""
    by_name: dict[str, list[Thunk]] = {}
    for binding in bindings:
        by_name.setdefault(binding.name, []).append(binding.value)
    names = MappingProxyType(dict.fromkeys(by_name, IMMUTABLE))
    for _ in range(ROUNDS):
        owners = Owners(names, view, qualified)
        updated = MappingProxyType(
            {
                name: SHARED if name in shared else join(_one(value(owners)) for value in values)
                for name, values in by_name.items()
            }
        )
        if updated == names:
            return names
        names = updated
    return MappingProxyType(dict.fromkeys(names, OWN))  # pragma: no cover - LIMIT bounds it


def _returned(func: Function, nodes: Sequence[ast.AST]) -> tuple[ast.expr, ...] | None:
    """The values `func` itself returns, not its nested functions; None if it is a
    generator or a coroutine, whose result is always new."""
    if isinstance(func, ast.AsyncFunctionDef):
        return None
    exits = tuple(n for n in nodes if isinstance(n, ast.Return | ast.Yield | ast.YieldFrom))
    nested = tuple(n for n in nodes if isinstance(n, SCOPES) and n is not func)
    inner = frozenset(id(n) for scope in nested for n in ast.walk(scope))
    own = tuple(n for n in exits if id(n) not in inner)
    if any(isinstance(node, ast.Yield | ast.YieldFrom) for node in own):
        return None
    return tuple(
        node.value for node in own if isinstance(node, ast.Return) and node.value is not None
    )


def _new(owner: Owner) -> Owner:
    """A new mutable container of immutable values is the function's own, not immutable."""
    return OWN if owner.base is Held.IMMUTABLE else owner
